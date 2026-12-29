"""docs/runbooks/workshop-setup.md quotes the product: its steps E2 (#1490) and 5 (#1433), then
the whole document.

E2 ends the workshop's spares. It first asks whether a deployer gave a participant a spare by
hand (ORGANIZERS §7.2, "A broken VM"): the server's roster and `spares.json` don't know of that
hand-over, so `!teardown spares` would end that participant's VM. A no sends `!teardown spares`;
a yes names every other spare. Here, with the bot's own grammar, builder, approvals and runner,
and `teardown.py`'s own functions: each command of E2 parses as written and ends the spares it
names and no other; and each line E2 tells the organizer to check or send is the product's,
written as E2 writes it (`P-<n>`, `<k>`, `i-…`, `…`). The spares are those of a workshop
launched since v0.2.27: none has an Elastic IP (#917).

Step 5 leaves rows out, and brings them back, several in one plan (#1428): its commands parse, as
written, and the lines it shows are `roster_sync.py`'s.

The runbooks are private: the public tree leaves them out (#773; export.py's DROP), so the
exported suite skips this module.
"""

import importlib
import json
import re
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from zab import pins
from zab.admin import autogrow, kept, planning, reads, rolled, wakerdown
from zab.admin.actions import Fleet
from zab.admin.approvals import Approvals, requirement
from zab.admin.fleet import read_roster, read_spares, scope_label
from zab.admin.grammar import Command, Context, Roster, parse
from zab.admin.runner import Ran, Runner, script

from .conftest import CONFIG, HARVARD, HASH, PRODUCTION, ROWS, TEST, make, posted
from .test_admin_approvals import received

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = ROOT / "docs" / "runbooks" / "workshop-setup.md"
pytestmark = pytest.mark.skipif(
    not RUNBOOK.exists(), reason="docs/runbooks/ is private: the exported tree has none"
)


def _aws(*names: str):
    """`workshop/aws/` and `workshop/admin/` scripts, imported by path, as their own tests do."""
    for sub in ("aws", "admin"):
        path = str(ROOT / "workshop" / sub)
        if path not in sys.path:
            sys.path.insert(0, path)
    return tuple(importlib.import_module(name) for name in names)


TEARDOWN, LAUNCH, AWS, ADOPT, POWER, PROTECT = _aws(
    "teardown", "launch", "aws_common", "adopt_spare", "power", "protect"
)
PUSH, STATUS, WAKER, ZULIP, SYNC = _aws(
    "push_config", "status", "push_waker", "zulip_provision", "roster_sync"
)
#: The runbook's three spares (step 6, `spares=3`), as the server lists them: it doesn't know
#: that a deployer gave `zab-spare-3` to a participant by hand, E2's example of a yes.
SPARES = ("zab-spare-1", "zab-spare-2", "zab-spare-3")
HANDED = "zab-spare-3"
FLEET = Fleet(HARVARD, ROWS, SPARES, PRODUCTION, others=(TEST,))
BOT = f"Workshop admin · {HARVARD.name}"


def test_step_5s_list_commands_and_lines_are_the_products():
    """#1433 item 5: `!roster remove` and `!roster restore` of two rows, as step 5 has them sent,
    are one plan each, one approver, no phrase, and their lines are the script's own, one a row,
    each cut at its `…`."""
    (sync,) = _aws("roster_sync")
    text = RUNBOOK.read_text(encoding="utf-8")
    step = text.split("\n### 5. ", 1)[1].split("\n### 6. ", 1)[0]
    blocks, two = fenced(step), ("alice", "bob")
    rows = [{"slug": slug, "name": "<Name>"} for slug in two]
    nothing = SimpleNamespace(vm=lambda tag, region: False)
    view = sync.View({}, frozenset(), [])
    for verb in ("remove", "restore"):
        assert [f"!roster {verb} <slug> <slug>"] in blocks
        command = f"!roster {verb} {' '.join(two)}"
        action = make(command, FLEET)
        need = requirement(action, FLEET, CONFIG)
        assert action.targets == two and (need.needed, need.phrase) == (1, ())
        done = sync.edit_rows(rows, verb, list(two), view, ROOT / "no-out", nothing, "r", {})
        shown = next(b for b in blocks if b[0].startswith(f"roster {verb}: "))
        assert shown[-1] == "dry run: nothing written" and len(shown) == 1 + len(done)
        for line, slug, said in zip(shown, two, done, strict=False):
            head, cut = line.replace("<slug>", slug).split("…")
            assert not cut and said.startswith(head), (line, said)


def e2() -> str:
    text = RUNBOOK.read_text(encoding="utf-8")
    return text.split("\nE2. **", 1)[1].split("\nE3. **", 1)[0]


def fenced(text: str) -> list[list[str]]:
    """The lines of each fenced block of `text`, a list item's unindented."""
    blocks: list[list[str]] = []
    block: list[str] | None = None
    for line in text.split("\n"):
        if line.strip().startswith("```"):
            if block is not None:
                blocks.append(block)
            block = [] if block is None else None
        elif block is not None:
            block.append(line.strip())
    return blocks


def commands() -> tuple[str, str]:
    """E2's two commands, the no's and the yes's, in that order."""
    found = [line for b in fenced(e2()) for line in b if line.startswith("!teardown")]
    assert len(found) == 2, found
    return found[0], found[1]


def dry_lines() -> list[str]:
    """E2's dry run, its `…` lines left out."""
    block = next(b for b in fenced(e2()) if b and b[0].startswith("terminate "))
    return [line for line in block if line != "…"]


class Ec2:
    """teardown.py's EC2, faked: each spare running or stopped, tagged as `launch.py` tags it,
    with no Elastic IP (#917)."""

    def __init__(self, scope, states: dict[str, str]):
        self.instances = []
        for n, (name, state) in enumerate(states.items(), 1):
            tags = AWS.tag_list(LAUNCH.participant_tags(name, scope))
            iid = f"i-{n:017x}"
            self.instances.append({"InstanceId": iid, "State": {"Name": state}, "Tags": tags})

    @staticmethod
    def _tagged(res, tags):
        have = AWS.tags_of(res)
        return all(have.get(k) == v for k, v in tags.items())

    def find_instances(self, tags, states, **kw):
        return [i for i in self.instances if self._tagged(i, tags) and i["State"]["Name"] in states]

    def find_addresses(self, tags):
        return []

    def protection(self, iid):
        return False, "stop"  # the runbook's spares: `!launch all spares=3`, no `protect`


def flag(argv, name: str) -> list[str]:
    return [argv[i + 1] for i, word in enumerate(argv) if word == name]


def shown(line: str) -> str:
    """A line of teardown.py's, written as E2 writes it."""
    return re.sub(r"\bi-[0-9a-f]{17}\b", "i-…", line)


def dry_run(text: str) -> list[str]:
    """`text`'s plan's dry run: the bot's own `teardown.py --dry-run` argv, run on the fake."""
    action = make(text, FLEET)
    (step,) = action.steps
    argv = step.dry_run
    assert argv is not None and "aws/teardown.py" in " ".join(argv) and "--dry-run" in argv
    scope = AWS.parse_tags(flag(argv, "--tag"))
    ec2 = Ec2(scope, {name: "running" if name == HANDED else "stopped" for name in SPARES})
    log: list[str] = []
    (region,), only = flag(argv, "--region"), flag(argv, "--only")
    code = TEARDOWN.teardown(ec2, scope, only=only, dry_run=True, region=region, log=log.append)
    assert code == 0, log
    return [shown(line) for out in log for line in out.split("\n")]


def test_e2s_commands_end_the_spares_they_name_and_no_other():
    """A no's `!teardown spares` ends every spare the server lists, the one handed over
    included, and E2's checks don't catch it (#1490); a yes's command ends those it names."""
    no, yes = commands()
    roster = Roster(FLEET.slugs, FLEET.spares)
    for text in (no, yes):
        parsed = parse(text, Context(HARVARD.bot.user_id, BOT, PRODUCTION, roster))
        assert isinstance(parsed, Command) and parsed.text() == text, parsed
    named = tuple(name for name in SPARES if name != HANDED)
    assert yes == "!teardown " + " ".join(named)
    assert make(no, FLEET).targets == SPARES and make(yes, FLEET).targets == named
    for text, ended in ((no, SPARES), (yes, named)):
        lines = dry_run(text)
        terminated = [line.split()[2] for line in lines if line.startswith("terminate ")]
        assert terminated == [f"ws-{name}" for name in ended], lines
        # E2's check: only `zab-spare-` names, no row's slug, and no line `keep i-…`
        assert not any(line.startswith(("keep ", "skip ")) for line in lines), lines
        assert set(dry_lines()) <= set(lines), (dry_lines(), lines)
    assert f"terminate i-… ws-{HANDED} (running, participant {HANDED})" in dry_run(no)


def test_e2s_phrase_and_approval_are_the_bots(store):
    """`!approve P-<n> <hash6> teardown <k>`, `<k>` the number of spares the command names, and
    a global admin's approval, as the bot answers it (`f"{mark} {decision.reason}"`)."""
    lines = [line for b in fenced(e2()) for line in b]
    for text in commands():
        action = make(text, FLEET)
        phrase = requirement(action, FLEET, CONFIG).phrase
        assert phrase == ("teardown", str(len(action.targets)))
        assert f"!approve P-<n> <hash6> {phrase[0]} <k>" in lines
        plan = posted(store, action, fleet=FLEET)
        decision = Approvals(store, CONFIG).approve(received(101), plan.id, HASH[:6], phrase)
        assert decision.ok, decision
        said = "✅ " + decision.reason.replace(plan.name, "P-<n>")
        assert said in lines, said


def test_e2s_refusals_are_the_bots():
    """The two refusals E2 quotes, as the bot answers a command it refuses (`f"❌
    {result.reason}"`): `!teardown spares` with no spare left, and a yes's command naming a
    spare that an `!adopt-spare` took (here `zab-spare-1`), which the server no longer lists."""
    flat = " ".join(e2().split())
    no, yes = commands()
    for text, spares in ((no, ()), (yes, ("zab-spare-2", "zab-spare-3"))):
        ctx = Context(HARVARD.bot.user_id, BOT, PRODUCTION, Roster(FLEET.slugs, spares))
        result = parse(text, ctx)
        assert not isinstance(result, Command), result
        assert f"❌ {result.reason}" in flat, result.reason


class Said(Runner):
    """The runner's own result lines, posted nowhere (as `test_organizers_doc`'s)."""

    def __init__(self) -> None:
        self.posted: list[str] = []

    async def _post(self, job, text):
        self.posted.append(text)

    async def _attach(self, bot, name, scrubbed):
        return f"[{name}](/user_uploads/x)"


async def test_e2s_result_is_the_runners_and_teardown_pys(store, tmp_path):
    """The result's head line, `Runner._result`'s for a done plan of the no's command, and its
    `spares.json` line, `teardown.forget_spares`'s for a spare whose VM it ended."""
    block = next(b for b in fenced(e2()) if b and b[0].startswith("✅ P-<n> approved"))
    no, _ = commands()
    action = make(no, FLEET)
    plan = posted(store, action, fleet=FLEET)
    said = Said()
    job = SimpleNamespace(plan=plan, bot=None, part="",
                          action=SimpleNamespace(steps=action.steps, applied=action.steps,
                                                 verb=action.verb, timeout=None))  # fmt: skip
    await said._result(job, plan, "done", [Ran("aws/teardown.py", 0)], "ok\n",
                       time.monotonic() - 5, None)  # fmt: skip
    head = said.posted[0].split("\n", 1)[0].replace(plan.name, "P-<n>")
    assert re.sub(r"done in [^,]+,", "done in …,", head) in block, head
    path = tmp_path / "spares.json"
    prefix = f"{scope_label(HARVARD)}/{HARVARD.aws.region}/"  # read_spares's
    iid = "i-0123456789abcdef1"
    entry = {"name": "zab-spare-1", "ip": "198.51.100.1", "instance_id": iid}
    path.write_text(json.dumps({f"{prefix}zab-spare-1": entry}))
    log: list[str] = []
    assert TEARDOWN.forget_spares(str(path), set(), prefix, log.append, frozenset({iid}))
    assert [shown(line.replace(prefix, "<WS>/<REGION>/")) for line in log] == [block[-1]], log


def test_the_summary_row_carries_e2s_question():
    """C1 of the review of #1491: the overview's row of the end doesn't send `!teardown spares`
    without E2's question."""
    lines = RUNBOOK.read_text(encoding="utf-8").split("\n")
    (row,) = [line for line in lines if line.startswith("| E1\N{EN DASH}E3 |")]
    assert "E2's question" in row, row


#: A spare that a deployer gave `alice` by hand for her broken VM (ORGANIZERS §7.2, "A broken
#: VM"); and that broken VM, which the server's copy of her row still names: each (instance,
#: address, host keys).
SPARE = ("i-0123456789abcdef1", "198.51.100.21", "SHA256:spare1")
BROKEN = ("i-0123456789abcdef0", "198.51.100.11", "SHA256:broken")


def handed_over(folder: Path, *, current: bool):
    """The workshop's files after that hand-over, in `folder`: (the workshop, its roster's path,
    `spares.json`'s entries). `current`: the deployer's copy, whose `alice` names the spare;
    else the server's, whose `alice` still names her broken VM. The spare's entry is unmarked
    in both ("marked or not", ORGANIZERS §7.2). `test_organizers_doc` uses it too."""
    iid, ip, keys = SPARE if current else BROKEN
    roster = folder / "roster.csv"
    roster.write_text("slug,first_name,last_name,email,host,ip,instance,host_keys\n"
                      f"alice,Alice,A,alice@example.org,ws-alice,{ip},{iid},{keys}\n"
                      "bob,Bob,B,bob@example.org,,,,\n")  # fmt: skip
    ws = replace(HARVARD, roster=str(roster), out_dir=str(folder))
    key = f"{scope_label(ws)}/{ws.aws.region}/zab-spare-1"
    spares = {key: {"name": "zab-spare-1", "instance_id": SPARE[0], "ip": SPARE[1],
                    "host_keys": SPARE[2]}}  # fmt: skip
    (folder / "spares.json").write_text(json.dumps(spares))
    return ws, roster, spares


class HandedOver(Ec2):
    """The VM a deployer gave `alice` by hand: still tagged `zab-spare-1`, stopped (its row's
    idle stop)."""

    def __init__(self, scope):
        super().__init__(scope, {"zab-spare-1": "stopped"})
        nic = [{"Association": {"PublicIp": SPARE[1]}}]
        self.instances[0].update(InstanceId=SPARE[0], NetworkInterfaces=nic)


def test_step_19_never_adopts_a_spare_handed_over_by_hand(tmp_path):
    """C2 of the review of #1491: step 19 never names a spare that a deployer gave a participant
    by hand. With the server's copy, whose `alice` still names her broken VM: the bot lists that
    spare, takes `!adopt-spare bob zab-spare-1`, and `adopt_spare.py`'s plan passes, to retag the
    participant's VM as bob's; only the VM's own record, once the hand-over's step 4 has written
    it, has the apply refuse (#1488). With the deployer's copy, both refuse."""
    text = RUNBOOK.read_text(encoding="utf-8")
    step = " ".join(text.split("\n### 19.", 1)[1].split("\n### 20.", 1)[0].split())
    assert "Never name a spare that a deployer gave a participant by hand" in step
    for current in (False, True):
        folder = tmp_path / ("current" if current else "stale")
        folder.mkdir()
        ws, roster, spares = handed_over(folder, current=current)
        listed = read_spares(ws, read_roster(str(roster)))
        scope = dict(ws.tags)
        rows, ec2 = AWS.read_roster(str(roster)), HandedOver(scope)
        args = {"slug": "bob", "spare": "zab-spare-1", "region": ws.aws.region, "workshop": scope}
        if current:
            assert listed == ()
            with pytest.raises(ADOPT.AdoptError, match="alice"):  # handed over to alice
                ADOPT.plan(rows, spares, ec2, **args)
            continue
        assert listed == ("zab-spare-1",)
        ctx = Context(HARVARD.bot.user_id, BOT, PRODUCTION, Roster(("alice", "bob"), listed))
        assert isinstance(parse("!adopt-spare bob zab-spare-1", ctx), Command)
        todo = ADOPT.plan(rows, spares, ec2, **args)
        assert todo["tags"] == {"Name": "ws-bob", "participant": "bob"}, todo
    owner = PUSH.VmOwner("alice", "", "ws-alice")  # what the by-hand step 4 wrote on it
    assert PUSH.owner_problem(owner, "bob", adopt=True) is not None
    mark = PUSH.OWNER_MARK
    wrote = f'{mark}JSON\n{{"slug": "alice"}}\n{mark}HOST\nws-alice\n{mark}END\n'
    read = SimpleNamespace(ok=True, stdout=wrote, stderr="", exit_code=0)
    with pytest.raises(ADOPT.AdoptError, match="says it is alice's VM"):
        ADOPT.check_record("zab-spare-1", SPARE[1], "known_hosts", lambda *a, **k: read)
    assert "unless the deployer had done ORGANIZERS §7.2's step 4 for it by then (#1488)" in step


# ------------------------------------------------------- the e-mail visibility check (#1538)


def test_no_step_sends_the_organizer_to_the_e_mail_setting():
    """#1538: steps 0.2 and 14 read the organization's default for *Who can access user's email
    address*, a setting that only an administrator changes, set once (BOOTSTRAP §5.2). No step
    names it now: 0.2 is a stub, and step 14 is `### 14. None`, between steps 13 and 15, so the
    steps after it keep their numbers. The Overview's *Not Zulip commands* names neither."""
    text = RUNBOOK.read_text(encoding="utf-8")
    assert "Who can access user's email address" not in text
    assert "Default user settings" not in text
    heads = [line for line in text.split("\n") if re.match(r"### 1[3-5]\. ", line)]
    assert [h.split(".", 1)[0] for h in heads] == ["### 13", "### 14", "### 15"], heads
    assert heads[1] == "### 14. None"
    step = " ".join(text.split("\n### 14. None\n", 1)[1].split("\n### 15.", 1)[0].split())
    assert step == (
        "The e-mail visibility check that was here is gone (#1538). The steps after it keep "
        "their numbers."
    )
    stub = " ".join(text.split("\n0.2. ", 1)[1].split("\n0.3. ", 1)[0].split())
    assert stub == (
        "**E-mail visibility:** nothing to check (#1538). The organization's default is set "
        "once (BOOTSTRAP §5.2), and what each row records is decided by its person's own "
        "setting, which step 4's lines show."
    ), stub
    overview = text.split("\n## Overview\n", 1)[1].split("\n## ", 1)[0]
    listed = " ".join(overview.split("**Not Zulip commands,**", 1)[1].split("\n\n", 1)[0].split())
    assert "step 14" not in listed and "0.2" not in listed and "e-mail" not in listed, listed
    assert listed.startswith(
        "because the docs give no command for them (each in the browser, never a terminal): "
        "subscribing `zab-provisioner` to the participants' channel (step 0.3);"
    ), listed


# --------------------------------------------------- the whole document, on a v0.2.29 server

#: The runbook's stand-ins, by a value each command of the test fleet takes (`FLEET`).
STAND_INS = {
    "<WS>": HARVARD.name, "<REGION>": "us-east-2", "<LIKE>": HARVARD.name,
    "<CO-ORGANIZER-ID>": "1234567", "<CHANNEL>": "XYZ Jan 2027",
    "<GIFT-SENTENCE>": "Accept any gift subscriptions you were e-mailed.",
    "<slug>": "alice", "<slugs>": "alice bob", "<your-slug>": "alice", "<new slug>": "alice",
    "<every other slug>": "alice bob", "<new-slug>": "alice-l", "<slug there>": "erin",
    "<n>": "42", "<hash6>": HASH[:6], "<k>": "3", "a <slug>": "alice",
}  # fmt: skip


def document() -> str:
    return RUNBOOK.read_text(encoding="utf-8")


def flat(text: str) -> str:
    return " ".join(text.split())


def section(start: str, end: str) -> str:
    """The document from the line that begins `start` to the one that begins `end`, one line."""
    return flat(document().split(f"\n{start}", 1)[1].split(f"\n{end}", 1)[0])


def test_every_placeholder_is_in_the_table_and_no_older_server_is_served():
    """One replace-all per value makes the commands ready to paste: each capital placeholder has
    its row under *Fill these in*, and each row's placeholder is used below. The roster is the
    channel's: `!roster import` is named once, for a workshop this runbook doesn't serve."""
    table, rest = document().split("\n## Overview\n", 1)
    listed = set(re.findall(r"<[A-Z][A-Z-]+>", table.split("| Placeholder |", 1)[1]))
    assert set(re.findall(r"<[A-Z][A-Z-]+>", document())) == listed
    assert all(name in rest for name in listed), listed
    assert document().count("!roster import") == 1 and "CSV" not in document()
    assert not re.search(r"v0\.2\.2[0-6]\b|\bDay [12]\b", document())
    (margin,) = [line for line in table.split("\n") if line.startswith("| `<VCPU-MARGIN>`")]
    assert "**Yours to set:**" in margin and not re.search(r"\| `?\d+`? \|$", margin)


def test_every_command_to_paste_parses():
    """Each `!` line of a fenced block, its stand-ins filled in, is a command as the bot it goes
    to reads it: a workshop's, or, for the server's own, `[global]`'s. `!vm` is a DM to a
    participant's bot."""
    ctx = Context(HARVARD.bot.user_id, BOT, PRODUCTION, Roster(FLEET.slugs, FLEET.spares))
    server = Context(CONFIG.global_bot.user_id, "Workshop admin", PRODUCTION, None)
    lines = [b[0] for b in fenced(document()) if len(b) == 1 and b[0].startswith("!")]
    assert len(lines) > 40, len(lines)
    for line in lines:
        text = line
        for name, value in STAND_INS.items():
            text = text.replace(name, value)
        text = re.sub(r"^(!roster (?:remove|restore)) alice alice$", r"\1 alice bob", text)
        read = [parse(text, c) for c in (ctx, server)]
        assert line == "!vm" or any(isinstance(r, Command) for r in read), (text, read)


def test_step_10_quotes_the_releases_pins():
    """The rollout plan's lines on the agent CLIs, the default models and the efforts, which this
    tree's `zab/pins.py` and `push_config.py` give, and the versions the Overview names."""
    lines = [line for b in fenced(document()) for line in b]
    pin = PUSH.agent_clis.Pins(pins.CODEX_VERSION, pins.CODEX_PACKAGE_SHA256,
                               pins.CLAUDE_VERSION, pins.CLAUDE_SHA256)  # fmt: skip
    models = {"codex": pins.CODEX_MODEL, "claude": pins.CLAUDE_MODEL}
    for said in (PUSH.agent_clis_line(pin), PUSH.default_models_line(models),
                 PUSH.default_efforts_line("medium"), PUSH.start_stopped_line(8)):  # fmt: skip
        assert any(same(line, said) for line in lines), said
    overview = section("## Overview", "## Hazards")
    assert f"pins Codex {pins.CODEX_VERSION} and Claude Code {pins.CLAUDE_VERSION}" in overview
    assert set(re.findall(r"→ (0\.\d+\.\d+)", document())) == {pins.CODEX_VERSION}


def same(shown_line: str, said: str) -> bool:
    """`said`, whole, as a line of the document that cuts it at its `…`."""
    parts = [re.escape(p) for p in shown_line.split("…")]
    return len(shown_line) > 20 and re.fullmatch(".*".join(parts), said) is not None


#: What the agent CLIs' step prints on a VM of the Nov 18 image, whose versions these are
MOVED = f"agent CLIs: codex 0.169.1 → {pins.CODEX_VERSION}, claude 2.1.311 → {pins.CLAUDE_VERSION}"


class Vm:
    """One VM behind `push_config.py`'s runner: every remote command answers, but the ones that
    hold `fail`, which fail."""

    def __init__(self, fail: str = "", timer: str = PUSH.IDLE_STOP_UNSET):
        self.fail, self.timer = fail, timer

    def __call__(self, argv, **kw):
        remote = argv[-1]
        if self.fail and self.fail in remote:
            return PUSH.RunResult(255 if self.fail == PUSH.OWNER_CMD else 1, "", "it failed")
        if remote == PUSH.OWNER_CMD:
            record = json.dumps({"slug": "alice", "repo": "alice"})
            out = f"{PUSH.OWNER_MARK}JSON\n{record}\n{PUSH.OWNER_MARK}HOST\nws-alice\n"
            out += f"{PUSH.OWNER_MARK}END\n"
            return PUSH.RunResult(0, out, "")
        login = json.dumps([{"name": "codex:login", "ok": False, "detail": ""}])
        answers = {
            PUSH.MKTEMP_CMD: "/tmp/zab-push.abcdef\n",  # noqa: S108 - pretend output
            PUSH.SERVICE_INSTALL_CMD: f"Installed zab.service\n{login}\n",
            PUSH.IDLE_STOP_PROBE_CMD: f"{self.timer}\n{PUSH.INSTANCE_MARK}{SPARE[0]}\n",
        }
        if "agent_clis.py" in remote and argv[0] == "ssh":
            return PUSH.RunResult(0, f"{MOVED}\n", "")
        if "sage_wrapper.py" in remote and argv[0] == "ssh":
            return PUSH.RunResult(0, "sage: unchanged: the image's\n", "")
        return PUSH.RunResult(0, answers.get(remote, ""), "")


def rolled_out(tmp_path, vm: Vm):
    """`rollout_vm` of a synced row, as step 10's rollout runs it, its waker on."""
    for kind in ("codex", "claude"):
        path = tmp_path / "alice" / f"{kind}.zuliprc"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"[api]\nemail={kind}@example.org\nkey=k\nsite=https://z.example.org\n")
    row = {"slug": "alice", "name": "Alice A", "email": "alice@example.org", "repo": "alice",
           "zulip_user_id": "101", "ip": "198.51.100.1", "host": "ws-alice"}  # fmt: skip
    pin = PUSH.agent_clis.Pins(pins.CODEX_VERSION, pins.CODEX_PACKAGE_SHA256,
                               pins.CLAUDE_VERSION, pins.CLAUDE_SHA256)  # fmt: skip
    opts = PUSH.Options(tag="v0.2.29", out_dir=tmp_path, agent_pins=pin, idle_stop_default=60,
                        lean_shared_default=True, has_waker={"alice": SPARE[0]})  # fmt: skip
    return PUSH.rollout_vm(row, opts, vm)


def rerun_starts() -> list[str]:
    """The starts of a failure that step 10 sends again, as its list gives them."""
    step = section("### 10.", "### 11.")
    listed = step.split("of every failed row start with one of ", 1)[1].split(" (this last", 1)[0]
    return re.findall(r"`([^`]+?) ?`", listed)


@pytest.mark.parametrize(
    ("fail", "starts", "again"),
    [
        (PUSH.OWNER_CMD, "ssh:", True),
        ("zab-push.abcdef/config.toml", "scp ", True),
        ("codex.zuliprc ", "install files:", True),
        ("tool install", "uv tool install:", True),
        ("/config.toml ", "install config:", True),
        ("agent_clis.py install", "agent CLIs:", True),
        (PUSH.SERVICE_INSTALL_CMD, "service install / doctor:", False),
    ],
)
def test_step_10_sends_again_what_a_rerun_finishes(tmp_path, fail, starts, again):
    """#1528, items 1, 8 and 9: where `push_config.py` stops a fresh VM's row, how its failure
    starts, and whether step 10 sends the rollout again for it or stops."""
    result = rolled_out(tmp_path, Vm(fail))
    assert result.failures and result.failures[0].startswith(starts), result.failures
    assert (starts.strip() in rerun_starts()) == again, (starts, rerun_starts())
    step = section("### 10.", "### 11.")
    assert again or "`service install / `" in step.split("Anything else is a stop", 1)[1]
    # the wheel in and no config: the release, no bridge; the CLIs' failure alone lets it start
    assert result.installed == (starts in ("agent CLIs:", "service install / doctor:"))


def test_step_10s_notes_are_the_first_rollouts_and_a_reruns(tmp_path):
    """The notes of a fresh VM's row, exactly those of Dec 14's first rollout on fresh VMs; and,
    once its timer is on, a rerun's row has no idle-stop note."""
    first = rolled_out(tmp_path, Vm())
    assert first.ok and first.sign_in_pending, first.failures
    assert first.notes == [MOVED, "idle stop: after 60 min"]
    step = section("### 10.", "### 11.")
    note = first.notes[0].replace("0.169.1", "<old>").replace("2.1.311", "<old>")
    assert f"`note: {note}`" in step
    assert f"`note: {first.notes[1]}`" in step
    again = rolled_out(tmp_path, Vm(timer=PUSH.IDLE_STOP_ON))
    assert again.ok and not any(n.startswith("idle stop") for n in again.notes), again.notes
    assert "a row whose idle stop was on already has no `note: idle stop: …`" in step


def test_step_10s_check_is_the_results_summary():
    """#1938: the line under the headline of a first rollout that needs nothing, each row's sign-in
    pending; and how an interrupted rollout's message goes on (hazard 1)."""
    said = rolled.text([rolled.Rolled(HARVARD.name, "done", 42, 42, 42)], own=True)
    step = section("### 10.", "### 11.")
    assert said.startswith("**Nothing is left to do.** ") and said.replace("42", "<n>") in step
    goes_on = "What it did to each row, and what to send:"
    assert f'check = f"{goes_on}' in Path(planning.__file__).read_text()
    assert f"`{goes_on}`" in section("1. **Restarts of the bots.**", "2. **Zulip's edit rate.**")


def test_step_10_reads_a_reruns_plan_as_the_bot_writes_it():
    """The settings lines of a first rollout's plan and of its rerun's (`kept.notes`), and the
    status table's cells of a row the first run left stopped, or without its config."""
    step = section("### 10.", "### 11.")
    defaults, rows = DEFAULTS, ("alice", "bob")
    got = kept.resolve({}, rows, {}, {})
    first = kept.notes({}, got, {}, {}, defaults)
    assert "from the record, 2 have no readable record, below. Each row has" in first[0]
    assert "from the record, <n> have no readable record, below. Each row has" in step
    record = {row: kept.written(None, {}, defaults, "P-9") for row in rows}
    rerun = kept.notes({}, kept.resolve({}, rows, record, {}), record, {}, defaults)
    assert len(rerun) == 2 and "from the record, 2 not confirmed, below. Each row has" in rerun[0]
    assert "from the record, <n> not confirmed, below. Each row has the release's defaults" in step
    assert rerun[1].startswith("**Not confirmed** (") and "alice `steer=on` (P-9)" in rerun[1]
    done = {row: kept.confirmed(record[row]) for row in rows}  # only a run that ends done
    assert "no change on any row" in kept.notes({}, got, done, {}, defaults)[0]
    assert planning._power("stopped") == "start, then stop" == planning.START_THEN_STOP
    assert planning._power("inactive") == "left running" and planning._power("unreachable") == "?"
    assert "`left running` or `start, then stop` under `power`" in step
    image = f"{STATUS.MARK}VERSION\n0.2.29\n\n{STATUS.MARK}SERVICE\ninactive\n\n{STATUS.MARK}END\n"
    row = {"slug": "alice", "ip": "198.51.100.1"}
    read = STATUS.gather_vm(row, lambda argv, **kw: PUSH.RunResult(0, image, ""))
    assert (read.bridge, read.zab_version, read.running_turns) == ("inactive", "0.2.29", None)
    assert planning._turns(read.running_turns, str) == "?"
    assert "no configuration reads `inactive`, `0.2.29`, `?`" in step
    assert f"`{POWER.STOPPED_AGAIN}` under `power`" in step
    assert f"… {POWER.NOT_STOPPED_AGAIN.removeprefix('started, ')} (…): !stop <slug>" in step


def test_the_waker_and_the_vms_admit_a_synced_row_by_its_id_alone(tmp_path):
    """#1485, item 12 (#1459): steps 9 and 10 each write a synced row's Zulip ID and no e-mail, so
    hazard 4's `… now matches user <other id>` leaves nothing to close after them, and there is
    no second `!waker on all` (step 17). The lines quoted are the scripts'."""
    row = {"slug": "alice", "email": "alice@example.org", "zulip_user_id": "101", "repo": "alice"}
    assert WAKER.allowlist(row, "alice") == ([101], [])
    config = PUSH.render_config_toml(row)
    assert "allow_user_ids = [101]" in config and "allow_emails" not in config
    bots = [{"name": f"{kind}-alice", "instance_id": SPARE[0], "allow_user_ids": [101],
             "allow_emails": []} for kind in ("codex", "claude")]  # fmt: skip
    entry = {"workshop": [{"name": "harvard", "bots": bots}]}
    (line,) = WAKER.vm_lines(entry, "harvard", ["alice"])
    assert shown(line).replace("alice", "<slug>") in [x for b in fenced(document()) for x in b]
    users = [{"user_id": 202, "is_bot": False, "is_active": True, "full_name": "Other",
              "delivery_email": "alice@example.org"}]  # fmt: skip
    (report,) = ZULIP.match_rows([dict(row)], users, None, no_rebind=True)
    hazard = section("4. **A row whose Zulip user", "5. **GitHub's errors")
    said = ZULIP.refused_line(report).replace("alice", "<slug>")
    assert flat(said.replace("202", "<other id>").replace("101", "<id>")) in hazard, said
    skipped = ZULIP.skipped_line([report]).strip().replace("alice", "<slug>")
    assert all(f"`{skipped}`" in section(*at) for at in (  # the plan goes on without it (#1489)
        ("4. **A row whose Zulip user", "5. **GitHub's errors"), ("### 7.", "### 8."),
        ("### 15.", "### 16.")))  # fmt: skip
    (note,) = report.notes
    assert note.endswith("matches user 202); a rebind is done by hand")
    (gone,) = ZULIP.match_rows([dict(row)], [], None, no_rebind=True)
    assert gone.notes[0].replace("101", "<id>") in hazard, gone.notes
    assert ZULIP.bound_line([]) is None and ZULIP.bound_line(["alice"]).startswith(
        "newly bound, with a VM: "
    )


def test_a_retired_rows_address_refuses_a_sync_until_a_deployer_clears_it(tmp_path):
    """Step 7: a retired row keeps its `host` and e-mail (#604), so the same person's new account
    refuses every sync (`check_duplicates`); with `host` and `ip` cleared (ADMIN §3.3), the
    sync removes the row, which holds nothing else, and adds the new one. With the old account
    still in the channel, the sync gives the row the address the key sees there (#1629)."""
    retired = {c: "" for c in SYNC.ROSTER_COLUMNS}
    retired |= {"slug": "alice-a", "name": "Alice A", "email": "alice@example.org",
                "zulip_user_id": "101", "host": "ws-alice-a"}  # fmt: skip
    new = {"user_id": 202, "full_name": "Alice A", "delivery_email": "alice@example.org"}
    view = SYNC.View(me={}, bots=frozenset(), streams=[], members=[new], subscribers=1)
    checks = SimpleNamespace(vm=lambda tag, region: False)

    def sync(row):
        return SYNC.plan_sync([dict(row)], view, tmp_path, checks, "us-east-2", {}, {})

    refused = sync(retired)
    assert refused.refusals == ["duplicate email 'alice@example.org': rows alice-a and alice-a-2"]
    step = section("### 7.", "### 8.")
    assert "`refused: duplicate email '…': rows <slug> and <new slug>`" in step
    cleared = sync({**retired, "host": ""})
    assert not cleared.refusals and [s for s, _ in cleared.removed] == ["alice-a"]
    assert [r["zulip_user_id"] for r in cleared.rows] == ["202"]
    # the old account still in the channel: its row stays, with its address now, if the key sees one
    old = {"user_id": 101, "full_name": "Alice A", "delivery_email": "alice@example.com"}
    view.members.append(old)
    moved = sync(retired)
    assert not moved.refusals and [r["email"] for r in moved.rows] == [
        "alice@example.com", "alice@example.org"]  # fmt: skip
    assert '~ alice-a: e-mail "alice@example.org" -> "alice@example.com"' in SYNC.render_sync(
        moved, replace(view, me={"user_id": 9})
    )
    assert "gives the retired row (`~ <slug>: e-mail …`, #1629)" in step
    old["delivery_email"] = None  # hidden: refused, cleared or not
    assert sync(retired).refusals == sync({**retired, "host": ""}).refusals == refused.refusals
    assert "The old account leaves `#<CHANNEL>`" in step
    # the row's own account back, alone (Codex on 79f87728): matched by its ID, so no new row
    view.members[:] = [{**old, "delivery_email": "alice@example.org"}]
    for row in (retired, {**retired, "host": ""}):
        back = sync(row)
        assert not back.changes() and [r["slug"] for r in back.rows] == ["alice-a"]
    assert "gets no new row: a sync matches it to the retired one" in " ".join(step.split())


def test_step_19s_new_rows_are_those_roster_show_gives_no_vm():
    """Codex on 34ee3151 and a36788ef: a sync with nothing to change doesn't mean that every row
    has a VM. `!roster show` tells: `-` under `excluded` and `instance`, its own headings."""
    assert {("excluded", "excluded"), ("instance", "instance")} <= set(reads.COLUMNS)
    quoted = "Each row with `-` under `excluded` and `-` under `instance` is one"
    assert quoted in " ".join(section("### 19.", "### 20.").split())
    new = {c: "" for c in SYNC.ROSTER_COLUMNS} | {"slug": "alice", "zulip_user_id": "101"}

    def cells(row):
        return [reads._cell(row, key) for key in ("excluded", "instance")]

    assert cells(new) == ["-", "-"]
    assert cells(new | {"instance": "i-0abc"}) == ["-", "i-0abc"]
    assert cells(new | {"excluded": "yes"}) == ["excluded", "-"]


def test_a_named_rollout_is_sent_again_by_its_names():
    """Step 10's `all` is the first rollout's, before anyone works there: a late joiner's (step
    19) never goes again as `all`, which would interrupt every participant's turns."""
    assert "is sent again with the same names, never as `all`" in section("### 10.", "### 11.")
    row = "| `!rollout v0.2.29 <slugs>` |"
    (named,) = [line for line in document().split("\n") if line.startswith(row)]
    assert "a rerun names the same `<slugs>`, never `all`" in named
    # and after step 7's refused row, whose text goes on with `all` (Codex on ed8ab25a)
    assert "Go on with step 8, `all` everywhere." in section("### 7.", "### 8.")
    assert "**wherever that step's text sends `all`,**" in section("### 19.", "### 20.")


def test_a_named_launch_is_sent_again_by_its_names(wheels):
    """Step 19's `!launch <slugs>` has two steps, the launch and the scan, and a retry never
    launches the adopted spares again, as step 6's `!launch all spares=3` would."""
    assert len(make("!launch alice bob", FLEET).steps) == 2
    assert len(make("!launch all spares=3", FLEET).steps) == 3
    (named,) = [x for x in document().split("\n") if x.startswith("| `!launch <slugs>` |")]
    assert "the scan, step 2 of 2" in named
    assert "again, send the same `!launch <slugs>`" in named
    table = re.findall(r"^\| `(!.+? <slugs>)` \|", document(), re.M)
    assert len(table) == 6, table
    fleet = replace(FLEET, workshop=replace(HARVARD, alerts_channel=44))
    for sent in table:  # each parses and builds, for the rows it names alone
        sent = sent.replace("v0.2.29", "v0.2.2").replace("<slugs>", "alice bob")
        assert make(sent, fleet, wheels).targets == ("alice", "bob"), sent


def test_step_4_and_12_quote_the_rows_left_out():
    """The `+` line's bracket for a hidden address (#1538), and `power.py`'s words for a row with
    no VM (#1536, #1550), which is no target of `!stop all`."""
    assert SYNC.HIDDEN.format('"zab-provisioner"') in section("### 4.", "### 5.")
    step = section("### 12.", '**Check in:** "Setup day done"')
    for why in (POWER.EXCLUDED, POWER.HOST_KEPT, POWER.NO_VM):
        assert f"`skip <slug>: {why}`" in step, why
    assert make("!stop all", FLEET).targets == ("alice", "bob")  # carol and dave have no VM
    # which step 15 names all the same (Codex on ed8ab25a)
    assert make("!provision zulip all", FLEET).targets == ("alice", "bob", "carol", "dave")
    assert "give such a row its VM as step 19 does, but before step 15" in step
    # and which it releases: its own release would greet it on the setup day (Codex on 5bcc9dff)
    assert make("!provision zulip carol", FLEET).targets == ("carol",)
    assert "--hold" not in make("!provision zulip carol", FLEET).steps[0].argv
    own = "send `!provision zulip <slug>`, read as step 15 for that row"
    assert own in section("### 19.", "### 20.") and own in section("### A.3", "### A.4")
    end = "without the release that step 19 and Appendix A.3 end with (`!provision zulip` without"
    assert f"{end} `hold`)" in step


def test_step_4_syncs_again_before_a_launch_when_a_row_that_left_cant_be_checked(tmp_path):
    """Codex round 1 on 9696d6c8: `!launch all` would give a VM to the row of someone who left the
    channel, kept only because EC2 couldn't be read. The line is `roster_sync.py`'s."""

    def unread(tag, region):
        raise RuntimeError("no answer")

    row = {c: "" for c in SYNC.ROSTER_COLUMNS} | {"slug": "alice", "zulip_user_id": "101"}
    view = SYNC.View(me={"user_id": 9}, bots=frozenset(), streams=[], members=[], subscribers=0)
    checks = SimpleNamespace(vm=unread)
    plan = SYNC.plan_sync([row], view, tmp_path, checks, "us-east-2", {}, {})
    (said,) = [x for x in SYNC.render_sync(plan, view).split("\n") if x.startswith("= ")]
    quoted = re.findall(r"`(= <slug>: left the channel [^`]+)`", section("### 4.", "### 5."))
    assert len(quoted) == 1 and same(quoted[0].replace("<slug>", "alice"), said), said


def test_step_20s_split_and_lines_are_the_quick_starts():
    """The quick-start's two messages, and the two lines of the first that step 20 replaces."""
    step = section("### 20.", "### 21.")
    text = (ROOT / "docs" / "quickstart.md").read_text(encoding="utf-8")
    first, second = text.split("\n## Commands (type them in the topic)\n", 1)
    assert max(len(first), len(second)) < 9_900 and abs(len(first) - 9_400) < 100
    gift, stays = "1. **Accept any gifts,**", "- **If you keep your VM after the workshop,**"
    for start in (gift, stays):
        (line,) = [x for x in first.split("\n") if x.startswith(start)]
        assert f"`{start}`" in step
        assert start != gift or f"its gift line {len(line)} of them" in step
        assert start != stays or "for its month" in line


#: The commands that the runbook approves with no phrase, as the test fleet takes them.
NO_PHRASE = (
    "!launch all spares=3", "!provision zulip hold all", "!provision repos all", "!waker on all",
    "!start all", "!provision zulip all", "!provision repos invites-only all",
    "!adopt-spare carol zab-spare-1", "!protect on all",
)  # fmt: skip


@pytest.mark.parametrize(
    ("sent", "phrase"),
    [
        ("!rollout v0.2.2 all", "rollout <n>"),
        ("!stop all", "stop <n>"),
        ("!retire alice unsynced", "retire 1 unsynced"),
        *((sent, "") for sent in NO_PHRASE),
    ],
)
def test_each_approval_line_has_its_plans_phrase(sent, phrase, wheels):
    """What the runbook has the maintainer approve with: the phrase of steps 7, 10 and 12, and
    none elsewhere, where it says `one approver, no phrase`."""
    ws = replace(HARVARD, alerts_channel=44)
    fleet = replace(FLEET, workshop=ws, held=False, release="v0.2.2", settings=())
    need = requirement(make(sent, fleet, wheels), fleet, CONFIG)
    assert " ".join(need.phrase) == phrase.replace("<n>", "2"), need
    assert need.needed == (2 if "retire" in sent else 1)
    assert not phrase or phrase in document()
    assert "<n>" not in phrase or f"\n!approve P-<n> <hash6> {phrase}\n" in document()


def test_step_6_quotes_launch_pys_dry_run():
    """A row's two lines and the summary of `!launch`'s dry run: no Elastic IP (#917)."""
    ec2 = SimpleNamespace(find_instances=lambda *a: [], image_root_gb=lambda image: None)
    opts = SimpleNamespace(ami="<AMI>", instance_type="m7a.2xlarge", key_name="k", only=None,
                           security_group_id="sg-1", tag=["workshop=w"], dry_run=True)  # fmt: skip
    log, summary = [], LAUNCH.Summary()
    row = {"slug": "alice", "email": "alice@example.org"}
    LAUNCH.launch([row], ec2, opts, log=log.append, summary=summary)
    said = [line.replace("alice", "<slug>") for line in log if line.startswith("[alice] would")]
    said += summary.text().replace("launched 1,", "launched <n+3>,").split("\n")
    lines = [line for b in fenced(document()) for line in b]
    assert len(said) == 4, said
    for line in said:
        assert any(line.strip() == x or same(x, line) for x in lines), line


def test_step_10s_first_step_gives_the_waker_the_keys(tmp_path, wheels, capsys):
    """#1489: with step 9's opt-ins, a rollout has three steps, the waker's keys first; and the
    lines of that step's dry run."""
    bots = [{"name": f"{kind}-{slug}", "instance_id": SPARE[0]}
            for slug in ("alice", "bob") for kind in ("codex", "claude")]  # fmt: skip
    entry = {"name": HARVARD.name, "organizers_channel": 1, "bots": bots}
    (tmp_path / "config.toml").write_text(WAKER.render_shared([entry]))
    steps = make("!rollout v0.2.2 all", FLEET, replace(wheels, waker=str(tmp_path))).steps
    assert [script(s.argv) for s in steps] == [
        "admin/push_waker.py", "admin/push_config.py", "admin/status.py"]  # fmt: skip
    step = section("### 10.", "### 11.")
    for n, name in enumerate(
        ("admin/push_waker.py exited <code>", "admin/push_config.py exited 1")
    ):
        assert f"`❌ … failed at step {n + 1} of 3: {name}. Nothing after it ran`" in step
    args = SimpleNamespace(workshop="<WS>", keys=tmp_path, apply=False)
    assert WAKER.refresh_shared(args, [{"slug": "carol"}], tmp_path, []) == 0
    copied, left = capsys.readouterr().out.splitlines()
    assert copied == "DRY RUN: the bots' keys copied to <WS>'s waker for 0 rows: none"
    assert copied.replace("0 rows: none", "<n> rows: <every slug>") in step
    assert left.startswith("not refreshed: carol: ") and "`not refreshed: <slug>: …`" in step


#: The five settings' defaults, as steps 10 and 11 show them.
DEFAULTS = {"steer": "on", "multi-party": "on", "raw-log": "off", "unmentioned": "last",
            "claude-effort": "medium"}  # fmt: skip


@pytest.mark.skipif(not hasattr(kept, "overwritten"), reason="#1701 isn't merged")
def test_steps_10_and_11_quote_what_the_vms_run_with():
    """#1163: the plan's line on fresh VMs, whose bridge doesn't run, and `!status all`'s on VMs
    that all run with their record."""
    lines = [line for b in fenced(document()) for line in b]

    def seen(**vm):
        return kept.on_vms({"vms": [{"slug": s, **vm} for s in ("alice", "bob")]}, ("alice", "bob"))

    fresh = seen(bridge="inactive")
    (said,) = kept.overwritten(fresh, {}, {"rows": {}, "defaults": DEFAULTS}, release="v0.2.29")
    assert said.replace("alice, bob", "<every slug>") in lines, said
    record = {s: kept.written(None, {}, DEFAULTS, "P-9") for s in ("alice", "bob")}
    (said,) = kept.compared(seen(bridge="active", settings={"running": DEFAULTS}), record)
    assert said.replace("the 2 rows", "the <n> rows") in lines, said
    (said,) = kept.compared(seen(bridge="stopped"), record)
    assert said.startswith("**Not compared** (each may differ): ") and "(not read, stopped)" in said
    own = {"running": DEFAULTS, "chosen": {"unmentioned": "all"}}
    _, said = kept.compared(seen(bridge="active", settings=own), record)
    assert said.startswith("**Chosen by the participant** ")
    checks = section("### 21.", "## The day after")
    assert "`**Not compared** …`" in checks and "`**Chosen by the participant** …`" in checks


def test_step_21_names_the_topics_of_the_alerts_channel():
    """The waker posts a VM it couldn't start in a topic of its own, not the bot's `waker`."""
    waker = (ROOT / "src/zab/waker/service.py").read_text(encoding="utf-8")
    assert 'topic="VM wake failures"' in waker
    checks = section("### 21.", "## The day after")
    for topic in ("VM wake failures", wakerdown.TOPIC, autogrow.TOPIC):
        assert f"`{topic}`" in checks.split("21.4.", 1)[1], topic


def test_e3s_refusal_is_protect_pys():
    """#1488: a row whose VM is gone refuses `!protect on all`, and nothing is protected."""
    log: list[str] = []
    ec2, scope = SimpleNamespace(find_instances=lambda *a: []), {"workshop": "w"}
    assert PROTECT.protect(ec2, scope, only=["alice"], dry_run=True, log=log.append) == 1
    step = document().split("\nE3. **", 1)[1]
    assert log[0].startswith("alice: no live instance with ") and len(log) == 1
    assert "`<slug>: no live instance with …`" in step
