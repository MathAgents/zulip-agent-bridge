"""The upgrade runbook's newest section, `docs/runbooks/upgrades.md`'s `## 0.2.27` (#1522), quotes
what the bot and the scripts say, and gives commands to paste. Here each line it quotes of the
checks before the upgrade (#1485's spare handed over by hand, #1407's tags) and of what changes
after it is printed by the code, then matched, whole, with the section's code spans and text
blocks: in a span, `…` and a `<placeholder>` stand for any text. Each command it sends parses with
the bots' grammar, and each block it takes from ADMIN or from a test is that block.

Step 0 runs on a server at v0.2.26, which no test here can run: its lines were read in that
release's code when the section was written. They are the same in this tree's, but for one of
`protect.py`'s, which its test names.

The runbooks are private (#773), so the exported suite skips this module; and a release's section
is a record once a later one is written above it, so it is held only while it is the newest."""

import json
import pathlib
import re
import textwrap

import adopt_spare
import aws_common as ac
import power
import protect
import push_config as pc
import push_waker
import pytest
import scan_hosts

from zab.admin import actions, costs, ghtoken, grammar, kept, planning
from zab.core import catchup
from zab.waker import service

from . import test_aws, test_deploy_wheel_record, test_retag
from . import test_power as tp
from . import test_spare_idle_stop as ts
from .scope import with_tag

ROOT = pathlib.Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "upgrades.md"
if not RUNBOOK.exists():
    pytest.skip("docs/runbooks/ is private: the exported tree has none", allow_module_level=True)
HEAD, SECTION = RUNBOOK.read_text().split("\n## ", 2)[1].split("\n", 1)
if HEAD != "0.2.27":
    pytest.skip(f"the newest section is {HEAD}'s", allow_module_level=True)

#: The section's fenced blocks (their language, their text without its indent), and its prose.
_FENCE = re.compile(r"(?ms)^( *)```(\w*)\n(.*?)^\1```$")
BLOCKS = [(m[2], textwrap.dedent(m[3])) for m in _FENCE.finditer(SECTION)]
PROSE = " ".join(_FENCE.sub("\n", SECTION).split())
SPANS = [a or b for a, b in re.findall(r"``(.+?)``(?!`)|(?<!`)`([^`]+)`(?!`)", PROSE)]
SPANS += [line for _, text in BLOCKS for line in text.splitlines()]


def quoted(line: str) -> bool:
    """Whether a span or a block's line is `line`, its `…` and `<placeholders>` any text."""
    line = " ".join(line.split())
    for span in SPANS:
        span = " ".join(span.split()).replace("zab-spare-N", "zab-spare-<N>")
        text = re.sub(r"…|<[^<>]+>", "", span).strip()
        if len(text) < min(40, 0.4 * len(line)):
            continue  # mostly placeholders: it would match anything
        pattern = re.sub(r"…|<[^<>]+>", "\0", span)
        if re.fullmatch(re.escape(pattern).replace("\0", ".+?").replace("\\\0", ".+?"), line):
            return True
    return False


def test_a_line_that_differs_is_not_quoted():
    """`quoted` itself: a whole line, with nothing before or after it, and no near miss."""
    assert quoted("zab-spare-1 i-0aaa (running): unchanged")
    assert not quoted("zab-spare-1 i-0aaa (running): unchanged, too")
    assert not quoted("zab-spare-1 i-0aaa (running): not changed")


def test_the_spares_plan_prints_what_step_0_quotes(tmp_path, monkeypatch, capsys):
    """`!start spares`'s first step, `power.py`: a stopped spare, a running one, an adopted one,
    one whose address a row holds, one stopping; and `!stop zab-spare-N`'s dry run."""
    roster, spares = tmp_path / "roster.csv", tmp_path / "spares.json"
    roster.write_text(tp.ROSTER.replace("ws-bob,203.0.113.2", "ws-bob,203.0.113.14"))
    at = "nt-agents-2026/us-west-2/zab-spare-"
    entries = {f"{at}{n}": {"name": f"zab-spare-{n}", "ip": f"203.0.113.1{n}"} for n in range(1, 6)}
    entries[f"{at}2"]["adopted_by"] = "erin"
    spares.write_text(json.dumps(entries))
    ec2 = tp.FakeEc2()
    for n, state in ((1, "running"), (3, "stopped"), (4, "running"), (5, "stopping")):
        ec2.add(f"i-0{n}", f"203.0.113.1{n}", state, tp.vm(f"zab-spare-{n}"))
    ec2.slow.add("i-05")
    monkeypatch.setattr(power, "Ec2", lambda region, **kw: ec2)
    argv = ["--roster", str(roster), "--spares-file", str(spares), "--region", "us-west-2"]
    with_tag(power.main, [*argv, "--start", "--spares", "--dry-run"])
    said = [line for line in capsys.readouterr().out.splitlines() if "spare" in line]
    said = [line for line in said if line.startswith(("skip", "zab-spare"))]
    assert len(said) == 5, said
    for line in said:
        assert quoted(line), line
    with_tag(power.main, [*argv, "--stop", "--only", "zab-spare-1", "--dry-run"])
    (stop,) = [x for x in capsys.readouterr().out.splitlines() if x.startswith("zab-spare-1 ")]
    assert stop.endswith("would stop") and quoted(stop), stop
    with_tag(power.main, [*argv, "--start", "--only", "zab-spare-3"])
    (start,) = [x for x in capsys.readouterr().out.splitlines() if x.startswith("zab-spare-3 ")]
    assert start.endswith("(stopped): start requested") and quoted(start), start
    assert quoted("would start 1, unchanged 1, failed 0") and quoted("dry run: nothing changed")


def test_the_spares_result_prints_what_step_0_quotes():
    """Its second step, `spare_idle_stop.py`: a spare, one handed over to alice by hand, and one
    whose key isn't its console's."""
    record = json.dumps({"slug": "alice", "repo": "MathAgents/alice"})
    mark = pc.OWNER_MARK
    alice = {ts.ONE: f"{mark}JSON\n{record}\n\n{mark}HOST\nws-alice\n{mark}END\n"}
    for ssh, code in (
        (ts.FakeSsh(), 0),
        (ts.FakeSsh(owners=alice), 1),
        (ts.FakeSsh(key="ssh-ed25519 aW1wb3N0b3I="), 1),
    ):
        got, lines = ts.give(ts.FakeEc2(ts.RUNNING), ssh, ["zab-spare-1"])
        assert got == code, lines
        assert quoted(lines[0]), lines[0]
        assert code or quoted(lines[-1]), lines[-1]
    (line,) = [x for _, b in BLOCKS for x in b.splitlines() if "the VM says it is" in x]
    assert line.endswith("not the spare zab-spare-N: nothing installed")
    ending = costs.spares_said({"spares": 3, "spares_running": 1})
    assert ending == " · spares: 1 of 3 running" and quoted(ending)


def test_the_tag_check_prints_what_step_0_quotes():
    """`!protect on all`'s dry run finds each row's VM by its `participant` tag, exactly: a VM
    that isn't protected, and a row whose VM has another tag. Of one protected already, v0.2.26
    says `unchanged (protected, stops on shutdown)`, as the step quotes it; this tree's says that
    it would set the protection again."""
    ec2, log = test_aws.populated(), []
    assert protect.protect(ec2, test_aws.TAG, dry_run=True, log=log.append) == 0
    assert "`… would set …`" in PROSE and log[0].startswith("alice ") and ": would set " in log[0]
    assert quoted(log[-1])
    log.clear()
    assert protect.protect(ec2, test_aws.TAG, only=["Alice"], dry_run=True, log=log.append) == 1
    assert log == ["Alice: no live instance with workshop=nt-agents-2026"]
    assert "`<slug>: no live instance with workshop=<workshop>…`" in PROSE


def test_the_refusals_that_name_a_tag_are_quoted():
    """`!waker on`'s two, a login on the VM and a spare at the row's address, and `--rekey`'s."""

    def refused(tag: str) -> str:
        vm = {"InstanceId": "i-0123abcd", "Tags": ac.tag_list({"participant": tag})}
        row = {"slug": "alice", "ip": "203.0.113.1", "host": "ws-alice"}
        with pytest.raises(ValueError) as why:
            push_waker.check_owned(vm, row, "alice", [row])
        return str(why.value)

    assert quoted(refused("Some-Login"))
    assert quoted(f"waker deployment refused: {refused('zab-spare-3')}")
    detail = scan_hosts.SPARE_AT_IP.format(tag="zab-spare-3")
    assert quoted(f"the VM i-0123abcd at its ip is {detail}")


def test_what_the_waker_says_of_a_lost_vm_is_quoted():
    """#1407: the alert in topic `VM wake failures`, and the start of the participant's DM."""
    before = service.GONE_ALERT.split("{instance}")[1].split("{slug}")[0]
    assert f"``VM i-…{before}<slug>`" in PROSE
    after = service.GONE_ALERT.split("`{slug}`", 1)[1].split(". ", 1)[0]
    assert f"`<slug>`{after}. …" in PROSE
    assert f"`{service.GONE.split(': ', 1)[0]}: …`" in PROSE


def test_the_bots_new_lines_are_quoted():
    """`!version`'s token line (#1238), the two `busy:` answers (#1186, #1298), `all` with no VM
    (#1559), and `if-idle`'s skips (#996)."""
    assert quoted(ghtoken.line(ghtoken.Expiry(2e9), 1.9e9))
    assert quoted(ghtoken.line(ghtoken.Expiry(None, "GitHub answers 401"), 0).split(": ", 1)[1])
    assert quoted(planning.round_busy("P-7"))
    for text in (planning.round_busy("P-7"), planning.restart_busy("P-7")):
        assert f"`{text.removeprefix('busy: ').split('. ')[0]}`" in PROSE, text
    source = pathlib.Path(actions.__file__).read_text()
    assert "`all` names no row with a VM (an ip or instance in the roster), so" in source
    assert quoted("!rollout: `all` names no row with a VM (an ip or instance in the roster), so "
                  "nothing runs")  # fmt: skip
    assert quoted(f"skipped: {pc.NO_GATE}")
    assert "`skipped: its Codex daemon's unit would change …`" in PROSE
    assert "its Codex daemon's unit would change (" in pathlib.Path(pc.__file__).read_text()


def test_what_a_rows_result_may_say_is_quoted():
    """Step 5's note where the config didn't go in, the refused unit (#1435), the bridge's log
    line on a damaged row (#1427) and its notice."""
    note = pc.CONFIG_NOT_INSTALLED
    start, end = note.split("runs on, ")[0] + "runs on, …", note.rsplit("; ", 1)[1]
    assert f"`{start}; {end}`" in PROSE, note
    unit = (ROOT / "src/zab/commands/service.py").read_text()
    assert '"refusing to overwrite unmanaged unit: {path}"' in unit
    assert "`refusing to overwrite unmanaged unit: …`" in PROSE
    assert (
        '"Stored %s unreadable (%s): read as absent"'
        in (ROOT / "src/zab/core/store.py").read_text()
    )
    assert "`Stored <kind> unreadable (<error>): read as absent`" in PROSE
    assert f"`{catchup.EXPIRED}`" in PROSE


def test_each_command_it_sends_parses():
    """Each `!` command of a block of its own, as the bot that gets it reads it."""
    roster = grammar.Roster(("alice", "bob"), ("zab-spare-1",))
    release = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
    fill = {"<REVIEW_SHA256>": "0" * 64, "P-<n>": "P-7", "<hash6>": "0a1b2c", "<n>": "2",
            "<slug>": "alice"}  # fmt: skip
    seen = []
    for _, text in BLOCKS:
        for line in text.splitlines():
            if not line.startswith("!") or " on https://" in line or ", from " in line:
                continue  # not a command, or the first line of a plan
            for old, new in fill.items():
                line = line.replace(old, new)
            verb = line.split()[0]
            where = None if verb in ("!upgrade-server", "!upgrade-files") else roster
            if line == "!roster show if-idle":  # refused by design (step 0)
                continue
            got = grammar.parse(line, grammar.Context(901, "Workshop admin", release, where))
            assert isinstance(got, grammar.Command), (line, got)
            seen.append(verb)
    assert {"!protect", "!provision", "!start", "!roster", "!upgrade-server", "!upgrade-files",
            "!rollout", "!approve"} <= set(seen)  # fmt: skip


def test_the_privileged_files_are_listed_twice_alike():
    """Step 1's `P` lines and the plan's: the same files, each there and privileged, as many as
    the text says, and each with its item to read."""
    lists = [re.findall(r"(?m)^ *P [AM] (\S+)$", text) for _, text in BLOCKS]
    first, second = [found for found in lists if found]
    assert first == second == sorted(first) and len(set(first)) == 18
    assert "**Read the 18 `P` files' diffs" in PROSE and "eighteen privileged files" in PROSE
    paths = (ROOT / "workshop/adminserver/privileged-paths").read_text().splitlines()
    privileged = [p for p in paths if p and not p.startswith("#")]
    for path in first:
        assert (ROOT / path).is_file(), path
        assert any(path == p or path.startswith(f"{p}/") for p in privileged), path
        assert re.search(rf"- `{re.escape(path)}` \(", PROSE), path


def test_a_wrong_tag_is_corrected_by_the_bot_as_step_2_1_quotes(tmp_path, capsys, monkeypatch):
    """#1522: no block for a terminal reads or writes a tag. Step 0 reads, on v0.2.26, whether the
    row's `host` names its VM's tag, by the test (`owner_problem`) that lets v0.2.27's command take
    a row without an `instance`; step 2.1's lines are `adopt_spare.py --retag`'s."""
    assert not any("aws " in text for _, text in BLOCKS)
    rig = test_retag.Rig(tmp_path, capsys)
    monkeypatch.setattr(adopt_spare, "Ec2", lambda region, **config: rig.ec2)
    rig.by_ip()
    (row, vm) = (rig.rows["alice"], rig.ec2.instances[0])
    assert not ac.owner_problem("alice", vm, host=row["host"])
    said = rig.run("--dry-run")[1].splitlines()
    (block,) = [text for _, text in BLOCKS if "found by the row's ip" in text]
    assert len(said) == len(block.splitlines()) == 5
    for line in said:
        assert quoted(line.replace("vol-i-", "vol-").replace("eipalloc-i-", "eipalloc-")), line
    rig.ec2.fail = {test_retag.VM}
    failed = rig.run()[2].strip().replace(test_retag.VM, "…").replace("(RuntimeError: Una", "(…")
    assert "request it again, which tags what is left" in failed
    assert "`FAILED: … not tagged (…): request it again, which tags what is left`" in PROSE
    rig.ec2.fail = set()
    assert rig.run()[1].splitlines()[-1] == f"tagged {test_retag.VM}"
    row["host"] = "ws-alice"
    vm["Tags"] = ac.tag_list({**ac.tags_of(vm), "participant": "AliceL"})
    assert ac.owner_problem("alice", vm, host=row["host"]) == (
        "tagged participant=AliceL, not alice"
    )
    assert "FAILED: the VM at <ip> is tagged participant=<tag>, not <slug>" in PROSE
    assert rig.run()[0] == 1  # and the command refuses it, as step 0 says


def test_the_block_for_a_terminal_is_its_source():
    """The list of the wheels no record names is the program that `test_deploy_wheel_record` runs
    (#1462 items 24 and 31)."""
    shells = [text for kind, text in BLOCKS if kind == "sh"]
    program = test_deploy_wheel_record.LIST
    assert "'" not in program  # it goes in single quotes
    (block,) = [text for text in shells if "recorded_sha256" in text]
    assert block == (
        "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -c "
        f"'{program}' /var/lib/zab-admin/releases/wheels; echo \"exit $?\"\n# exit 0\n"
    )


def test_no_repair_of_a_spare_handed_over_is_named():
    """#1485 (Dec 23): no command repairs such a row; the step stops, and says so."""
    assert "**No command repairs such a row.**" in PROSE
    assert "the guides give no steps for it (BOOTSTRAP §13.3)" in PROSE
    assert not re.search(r"#1488|`place\b", PROSE)


def test_a_name_the_wheels_list_prints_is_never_pasted():
    """The wheels' directory is `zab-admin`'s to write, so a name there can hold a command: the
    block after the list takes a version the deployer types, never a listed name (Codex round 1
    on #1681). It is the refusal's own command (`kept._again`, #1462), for that version."""
    after = PROSE.split("**A fleet wheel no record names** (#1462", 1)[1]
    assert "Never paste it into a shell: a file's name can hold a command." in after
    moved = [text for kind, text in BLOCKS if kind == "sh" and " mv " in text]
    assert len(moved) == 1
    first, command = moved[0].splitlines()
    assert first == "V=X.Y.Z; W=zulip_agent_bridge-$V-py3-none-any.whl"
    wheel = "zulip_agent_bridge-0.2.24-py3-none-any.whl"
    assert f"`{command.replace('$W', wheel).replace('$V', '0.2.24')}`" in kept._again(wheel)
    assert "<name>" not in "".join(text for _, text in BLOCKS)
