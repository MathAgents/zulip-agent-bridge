"""The roster from the workshop's channel on the bot's side (#627): the grammar of `!roster
sync`, `remove`, `restore` and `rename`, their argument lists and hashes (`remove` and `restore`
of several rows in one plan, #1428), excluded rows in the fleet verbs and in `!roster show`, and
a sync with nothing to change, answered with no plan (#708). The script itself is
`tests/workshop/test_roster_sync.py`'s."""

from __future__ import annotations

import dataclasses
import re
import string
from pathlib import Path

import pytest

from zab.admin import actions
from zab.admin.actions import DRY_RUN, INPUTS, VERBS, ActionError, Live, Row
from zab.admin.approvals import CHANGE, requirement
from zab.admin.grammar import Command, NotInRoster, Rejected, Selection, parse
from zab.admin.plans import PENDING, REFUSED, STALE, UNCHANGED, Requirement

from .botkit import HARVARD, OLGA, fake_wheel, incoming
from .test_admin_actions import CONFIG, FLEET, OUT, PROV, PY, TAG, R, context, make
from .test_admin_runner import (
    approve,
    bot_of,
    calls,
    fake,
    posts,
    records,
    request,
    settle,
    site,
    start,
)

assert site  # a fixture, used by name

ORGANIZERS = Path(__file__).resolve().parents[2] / "docs" / "ORGANIZERS.md"

ROSTER_SYNC = f"{PY}/admin/roster_sync.py {R} {PROV} --out-dir {OUT} --region us-west-2 {TAG}"
WITH_CHANNEL = dataclasses.replace(
    FLEET, workshop=dataclasses.replace(FLEET.workshop, channel=46)
)  # fmt: skip
#: carol excluded (`!roster remove`): nothing provisioned, no VM
EXCLUDED = dataclasses.replace(
    WITH_CHANNEL,
    rows=tuple(dataclasses.replace(r, excluded=r.slug == "carol") for r in FLEET.rows),
)


# ------------------------------------------------------------------------------ the grammar


@pytest.mark.parametrize(
    ("message", "want"),
    [
        ("!roster sync", Command("roster sync")),
        ("!roster remove carol", Command("roster remove", selection=Selection(slugs=("carol",)))),
        ("!roster restore carol", Command("roster restore", selection=Selection(slugs=("carol",)))),
        (  # #1428: several rows, in roster order, as `!retire`'s
            "!roster remove alice carol dave",
            Command("roster remove", selection=Selection(slugs=("alice", "carol", "dave"))),
        ),
        (
            "!roster restore bob carol",
            Command("roster restore", selection=Selection(slugs=("bob", "carol"))),
        ),
        (
            "!roster rename carol carol-c",
            Command("roster rename", slug="carol", new_slug="carol-c"),
        ),
    ],
)
def test_the_roster_verbs_parse(message, want):
    assert parse(message, context(FLEET)) == want
    assert want.text() == message


@pytest.mark.parametrize(
    ("message", "kind", "why"),
    [
        ("!roster remove nobody", NotInRoster, "one slug names no row of this workshop's ro"),
        ("!roster rename nobody x", NotInRoster, "a slug of this workshop's roster"),
        ("!roster rename carol all", Rejected, "a new slug"),
        ("!roster rename carol zab-spare-1", Rejected, "a new slug"),
        ("!roster rename carol Carol", Rejected, "a new slug"),
        ("!roster rename carol -x", Rejected, "a new slug"),
        ("!roster rename carol", Rejected, "missing a new slug"),
        ("!roster sync all", Rejected, "not an option of !roster"),
        # #1428: the selection's own refusals, each with the usage line
        ("!roster remove all", Rejected, "name the rows to exclude, never `all` (!roster remove"),
        ("!roster restore all", Rejected, "name the rows to bring back, never `all` (!roster re"),
        ("!roster remove alice all", Rejected, "never `all` (!roster remove slug...)"),
        ("!roster remove spares", Rejected, "`spares` is not an option of !roster (!roster re"),
        ("!roster remove zab-spare-1", Rejected, "no spares here (!roster remove slug...)"),
        ("!roster restore alice zab-spare-1", Rejected, "no spares here (!roster restore slug"),
        ("!roster remove", Rejected, "no selection: name the rows to exclude (!roster remove"),
        ("!roster remove carol alice carol", Rejected, "`carol` is given twice"),
        ("!roster remove alice nobody", NotInRoster, "one slug names no row of this workshop"),
        ("!roster restore carol nobody bob", NotInRoster, "names no row of this workshop's"),
        ("!roster remove alice hold", Rejected, "`hold` is not an option of !roster"),
    ],
)
def test_a_malformed_roster_verb_is_rejected(message, kind, why):
    result = parse(message, context(FLEET))
    assert type(result) is kind and why in result.reason, result


# ------------------------------------------------------------------------------- the actions


def test_a_sync_reads_the_workshops_channel_and_is_hashed_on_its_dry_run(layout):
    action = make("!roster sync", layout, WITH_CHANNEL, plan="P-7")
    (step,) = action.steps
    changes = f"--changes {layout.runs}/P-7/roster-sync.txt"  # Codex round 1 on #641
    assert step.argv == tuple(f"{ROSTER_SYNC} --sync 46 {changes}".split())
    assert step.dry_run == (*step.argv, "--dry-run") and step.env == ()
    assert action.hashed == DRY_RUN and VERBS["roster sync"].nothing
    assert action.targets == () and action.status is None
    # the retired slugs and the other workshops' rosters are inputs, missing ones too
    assert action.inputs == (FLEET.workshop.roster, layout.retired, CONFIG.workshops[1].roster)
    assert requirement(action, WITH_CHANNEL, CONFIG).klass == CHANGE
    one = actions.plan_hash(action, release="r", digests=actions.digests(action),
                            live=Live(dry_run="+ drew\n", tmpdir="/t/P-1"))  # fmt: skip
    two = actions.plan_hash(action, release="r", digests=actions.digests(action),
                            live=Live(dry_run="+ dora\n", tmpdir="/t/P-1"))  # fmt: skip
    assert one != two  # an addition between plan and approval: STALE


def test_a_syncs_hash_covers_every_character_of_its_listing(layout):
    """Review of #641 (2): `normalize_dry_run` would read `bob-5s` and `bob-6s` as durations,
    and hash both alike; the sync's normalizer leaves its text as it is."""
    action = make("!roster sync", layout, WITH_CHANNEL, plan="P-7")
    assert VERBS["roster sync"].normalize is actions.normalize_exact

    def hashed(text):
        live = Live(dry_run=text, tmpdir="/var/lib/zab-admin/tmp/P-7")
        return actions.plan_hash(action, release="r", digests=actions.digests(action), live=live)

    five = "- bob-5s: not in the channel, and nothing is provisioned for it: removed\n"
    assert hashed(five) != hashed(five.replace("5s", "6s"))
    assert hashed('+ ann  (Zulip user 7)  "2026-10-31 14:02"') != hashed(
        '+ ann  (Zulip user 7)  "2026-10-31 14:03"'
    )


def test_a_sync_without_a_channel_is_refused(layout):
    with pytest.raises(ActionError, match=r"no participants' channel .* `!roster import`"):
        make("!roster sync", layout, plan="P-7")
    with pytest.raises(ActionError, match="needs its plan's name"):
        make("!roster sync", layout, WITH_CHANNEL)


@pytest.mark.parametrize("message", ["!roster sync", "!roster add erin"])
def test_the_other_rosters_and_the_retired_slugs_go_to_the_script(layout, tmp_path, message):
    other = tmp_path / "zab-test.csv"
    other.write_text("slug\nerin\n")
    Path(layout.retired).write_text("old\n")
    test = dataclasses.replace(CONFIG.workshops[1], roster=str(other))
    fleet = dataclasses.replace(WITH_CHANNEL, others=(test,))
    argv = make(message, layout, fleet, plan="P-7").steps[0].argv
    assert argv[argv.index("--retired") + 1] == layout.retired
    assert argv[argv.index("--workshop-roster") + 1] == f"zab-test={other}"


# ------------------------------------------------------------------ !roster add (#1534)

#: the grammar's words for `!roster add`'s argument (the design comment's §C)
OTHER_SLUG = 'the slug on an "o" line of !roster sync: a person it left out: !roster add other-slug'


@pytest.mark.parametrize("word", ["erin", "carol", "p-42-2"])
def test_roster_add_takes_any_slug_shaped_word(word):
    """Another workshop's slug, which this roster lacks: its shape alone, never `NotInRoster`
    (whose pointer would send the organizer to that workshop's bot); one of this roster's too,
    which the script refuses."""
    want = Command("roster add", other_slug=word)
    assert parse(f"!roster add {word}", context(FLEET)) == want
    assert want.text() == f"!roster add {word}"


@pytest.mark.parametrize(
    ("message", "why"),
    [
        ("!roster add", f"missing {OTHER_SLUG}"),
        ("!roster add all", f"expected {OTHER_SLUG}"),
        ("!roster add hold", f"expected {OTHER_SLUG}"),
        ("!roster add zab-spare-1", f"expected {OTHER_SLUG}"),
        ("!roster add Erin", f"expected {OTHER_SLUG}"),
        ("!roster add -erin", f"expected {OTHER_SLUG}"),
    ],
)
def test_roster_add_refuses_a_word_no_row_can_have(message, why):
    result = parse(message, context(FLEET))
    assert type(result) is Rejected and result.reason == why, result


#: Characters past ASCII: an accented letter, look-alikes of a letter, a digit and a hyphen, two
#: invisible ones and a no-break space
BEYOND_ASCII = ["\u00e9", "\u0430", "\uff41", "\u0663", "\u2010", "\u00ad", "\u200b", "\u00a0"]


@pytest.mark.parametrize(
    ("verb", "field"), [("!roster add", "other_slug"), ("!roster rename carol", "new_slug")]
)
def test_the_word_its_script_echoes_has_a_slugs_letters_and_length(verb, field):
    """#1549 item 4: `!roster add`'s word and `!roster rename`'s new slug, which their script's
    refusals and plan lines echo (`roster_sync.NOBODY`, `taken_refusal`), are 1 to 32 of the
    ASCII lower-case letters, digits and inner hyphens, and no keyword: never a mention, any
    other Markdown (`@`, `*`, `_`, a backtick, `[`, `:`, `#`, …), a link (`.`, `/`) or white
    space. The bot posts that output in a code fence (ADMIN §2.7, item 4), as
    `test_a_refused_add_shows_its_word_only_in_the_fenced_output` shows; its scrub (items 0 to
    3) is `test_scrub.py`'s."""
    ctx = context(FLEET)
    tried = [*map(chr, range(0x20, 0x7F)), *BEYOND_ASCII]
    taken = {c for c in tried if isinstance(parse(f"{verb} a{c}b", ctx), Command)}
    assert taken == set(string.ascii_lowercase + string.digits + "-")
    for word in ("a" * 32, "7", "a--b"):
        assert getattr(parse(f"{verb} {word}", ctx), field) == word
    for word in ("a" * 33, "-a", "a-", "all", "zab-spare-1"):
        assert not isinstance(parse(f"{verb} {word}", ctx), Command), word


def test_roster_add_adds_no_reserved_word():
    """The words no slug may be: `!roster add` brings none (no keyword, no setting)."""
    from zab.admin.grammar import RESERVED, SPECS

    assert SPECS["roster add"].keywords == SPECS["roster add"].settings == ()
    assert "other-slug" not in RESERVED and "erin" not in RESERVED


def test_roster_add_is_one_step_hashed_on_its_dry_run(layout):
    """Its argv, its file of approved changes, its hash (the dry run whole, as the sync's,
    and never `NOTHING`), its inputs (the other rosters and `retired-slugs.txt` among them) and
    its class: one approver, no phrase."""
    action = make("!roster add erin", layout, WITH_CHANNEL, plan="P-7")
    (step,) = action.steps
    changes = f"--changes {layout.runs}/P-7/roster-add.txt"
    assert step.argv == tuple(f"{ROSTER_SYNC} --add erin 46 {changes}".split())
    assert step.dry_run == (*step.argv, "--dry-run") and step.env == ()
    assert action.hashed == DRY_RUN and VERBS["roster add"].normalize is actions.normalize_exact
    assert not VERBS["roster add"].nothing
    assert action.targets == () and action.status is None
    assert action.inputs == (FLEET.workshop.roster, layout.retired, CONFIG.workshops[1].roster)
    assert requirement(action, WITH_CHANNEL, CONFIG) == Requirement(CHANGE, 1, ())


def test_roster_add_without_a_channel_is_refused(layout):
    with pytest.raises(ActionError) as refused:
        make("!roster add erin", layout, plan="P-7")
    assert str(refused.value) == (
        "this workshop has no participants' channel (`channel` in admin.toml): !roster add gives "
        "a row to one of its subscribers"
    )
    with pytest.raises(ActionError, match="!roster add needs its plan's name"):
        make("!roster add erin", layout, WITH_CHANNEL)


@pytest.mark.parametrize(
    ("message", "mode", "targets"),
    [
        ("!roster remove carol", "--remove carol", ("carol",)),
        ("!roster rename carol carol-c", "--rename carol carol-c", ("carol",)),
        # #1428: one step, every row named, in roster order, each its own argument
        (
            "!roster remove dave alice carol",
            "--remove alice carol dave",
            ("alice", "carol", "dave"),
        ),
    ],
)
def test_the_rows_verbs_are_hashed_on_their_inputs(layout, message, mode, targets):
    action = make(message, layout)
    assert action.steps[0].argv == tuple(f"{ROSTER_SYNC} {mode}".split())
    assert action.steps[0].dry_run == (*action.steps[0].argv, "--dry-run")
    assert len(action.steps) == 1 and action.hashed == INPUTS and action.targets == targets
    assert requirement(action, FLEET, CONFIG) == Requirement(CHANGE, 1, ())  # one, no phrase


def test_restore_takes_an_excluded_row_and_remove_one_that_isnt(layout):
    action = make("!roster restore carol", layout, EXCLUDED)
    assert action.steps[0].argv == tuple(f"{ROSTER_SYNC} --restore carol".split())
    with pytest.raises(ActionError, match="carol is not excluded: nothing to restore"):
        make("!roster restore carol", layout)
    with pytest.raises(ActionError, match="carol is excluded already: !roster restore carol"):
        make("!roster remove carol", layout, EXCLUDED)
    assert make("!roster rename carol carol-c", layout, EXCLUDED).targets == ("carol",)


#: carol and dave excluded; alice and bob not
TWO_EXCLUDED = dataclasses.replace(
    WITH_CHANNEL,
    rows=tuple(dataclasses.replace(r, excluded=r.slug in ("carol", "dave")) for r in FLEET.rows),
)


def test_a_list_mixing_excluded_rows_and_others_goes_to_the_dry_run(layout):
    """#1428, criterion 3 (Codex round 1): a list is checked by the script's dry run alone,
    which names every row it refuses, its mark or what it holds, on a line of its own, all in
    one refusal shown whole (`tests/workshop/test_roster_sync.py`, and the bot's test below).
    A refusal here would be cut at `NOTE_CHARS`, and would hide the rows provisioned. One row
    keeps #627's refusal here, word for word (above)."""
    for message, mode in [
        ("!roster remove alice carol bob dave", "--remove alice bob carol dave"),
        ("!roster restore alice carol bob dave", "--restore alice bob carol dave"),
        ("!roster remove carol dave", "--remove carol dave"),  # every one excluded already
        ("!roster restore alice bob", "--restore alice bob"),  # none excluded
    ]:
        action = make(message, layout, TWO_EXCLUDED)
        assert action.steps[0].argv == tuple(f"{ROSTER_SYNC} {mode}".split()), message


#: roster_sync.py's dry run refusing three rows of a list, each its own way (#1428)
REFUSED_ROWS = """\
print("refused: alice: excluding it is refused: it has a VM (ws-alice); its end is !retire's",
      file=sys.stderr)
print("refused: bob: excluded already: nothing to change", file=sys.stderr)
print("refused: carol: excluding it is refused: a bot named Claude · carol exists; its end is "
      "!retire carol unsynced, unless retired already (no VM in the roster: any VM its plan finds "
      "with its tag goes too, unsynced)", file=sys.stderr)
print("nothing written", file=sys.stderr)
sys.exit(1)
"""


async def test_a_refused_list_names_every_row_under_the_refusal(site):
    """#1428, criterion 3 (Codex round 1): the dry run's every `refused:` line is shown under
    the plan's refusal, a mark beside what a row holds, none cut with the reason."""
    fake(site, "admin/roster_sync.py", REFUSED_ROWS)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster remove alice bob carol")
        assert plan.state == REFUSED
        assert plan.note == "the dry run failed: admin/roster_sync.py exited 1"
        said = posts(site)[-1]
        assert said.startswith(f"❌ {plan.name} refused: the dry run failed"), said[:200]
        for line in REFUSED_ROWS.split('print("')[1:]:
            assert line.split('"')[0] in said, (line, said)
        assert "nothing written" in said
    finally:
        await srv.close()


#: roster_sync.py's `--add` refusing its slug, `NOBODY`'s words (#1534)
ADD_REFUSED = """\
slug = sys.argv[sys.argv.index("--add") + 1]
print(f"refused: {slug}: !roster sync leaves nobody out for it now: ...", file=sys.stderr)
print("nothing written", file=sys.stderr)
sys.exit(1)
"""


async def test_a_refused_add_shows_its_word_only_in_the_fenced_output(site):
    """#1549 item 4: the refusal that echoes `!roster add`'s word is posted under the plan's
    refusal, which names no word of the command, in the fenced block of the dry run's output
    (ADMIN §2.7, item 4), never as Markdown. The fake prints nothing to scrub: this shows the
    fence, not the scrub."""
    with_channel(site)
    fake(site, "admin/roster_sync.py", ADD_REFUSED)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster add erin-2")
        assert plan.state == REFUSED
        said = posts(site)[-1]
        head, fence, rest = said.partition("\n```text\n")
        why = "the dry run failed: admin/roster_sync.py exited 1"
        assert head == f"❌ {plan.name} refused: {why}; nothing was done"
        block, end, _ = rest.partition("\n```\n")  # then the audit footer
        assert fence and end, said
        assert "\nrefused: erin-2: !roster sync leaves nobody out for it now: ...\n" in block
        assert said.count("erin-2") == 1, said
    finally:
        await srv.close()


def test_a_hand_built_list_is_held_to_the_grammars_rules(layout):
    """Fail closed (#323): `all`, `spares`, a spare or a slug this roster lacks, in a `Command`
    built past the grammar, is refused all the same."""
    for selection, why in [
        (Selection(all=True), "names its rows, never `all`"),
        (Selection(spares=True), "takes no spares"),
        (Selection(spare_names=("zab-spare-1",)), "takes no spares"),
        (Selection(slugs=("alice", "erin")), "not in this roster"),
    ]:
        with pytest.raises(ActionError, match=why):
            actions.build(Command("roster remove", selection=selection), FLEET, layout=layout)


def test_a_hand_built_list_out_of_order_goes_in_roster_order(layout):
    """#1433 item 3: the step's slugs are `_targets`' roster order, never the selection's own:
    a `Command` built past the grammar, which orders it, names the same rows the same way."""
    for verb, fleet in (("roster remove", FLEET), ("roster restore", TWO_EXCLUDED)):
        command = Command(verb, selection=Selection(slugs=("dave", "alice", "carol")))
        action = actions.build(command, fleet, layout=layout)
        mode = f"--{verb.split()[1]}"
        assert action.steps[0].argv[-4:] == (mode, "alice", "carol", "dave"), verb
        assert action.targets == ("alice", "carol", "dave")


def test_the_hash_covers_every_row_named_and_the_roster(layout, tmp_path):
    """#1428, criterion 6: a plan of other rows, or one whose roster changed between the plan
    and the approval, hashes differently: STALE."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug\nalice\nbob\ncarol\ndave\n")
    ws = dataclasses.replace(FLEET.workshop, roster=str(roster))
    fleet = dataclasses.replace(FLEET, workshop=ws)

    def hashed(message):
        action = make(message, layout, fleet)
        return actions.plan_hash(action, release="r", digests=actions.digests(action), live=Live())

    both = hashed("!roster remove alice bob")
    assert both == hashed("!roster remove bob alice")  # the same rows: the same plan
    assert both not in {hashed("!roster remove alice"), hashed("!roster remove alice carol")}
    roster.write_text("slug\nalice\nbob\ncarol\ndave\nerin-2\n")  # a sync since the plan
    assert hashed("!roster remove alice bob") != both


# ------------------------------------------------------------------ excluded rows elsewhere


@pytest.mark.parametrize(
    "message",
    ["!status all", "!provision zulip all", "!provision repos all", "!deactivate-bots all",
     "!teardown all unsynced", "!launch all"],
)  # fmt: skip
def test_all_never_names_an_excluded_row(layout, message):
    assert "carol" not in make(message, layout, EXCLUDED).targets
    assert "carol" in make(message, layout, WITH_CHANNEL).targets


@pytest.mark.parametrize(
    "message",
    ["!launch carol", "!provision zulip carol", "!adopt-spare carol zab-spare-1",
     "!retire carol unsynced", "!deactivate-bots carol", "!teardown carol unsynced"],
)  # fmt: skip
def test_a_change_verb_naming_an_excluded_row_is_refused(layout, message):
    with pytest.raises(ActionError, match=r"carol excluded from the roster .*restore carol"):
        make(message, layout, EXCLUDED)


def test_the_read_still_names_an_excluded_row(layout):
    assert make("!status carol", layout, EXCLUDED).targets == ("carol",)


def test_the_fleet_reads_the_excluded_mark(tmp_path):
    from zab.admin import fleet

    ws = dataclasses.replace(CONFIG.workshops[0], roster=str(tmp_path / "roster.csv"))
    (tmp_path / "roster.csv").write_text("slug,excluded\nalice,\ncarol,yes\n")
    config = dataclasses.replace(CONFIG, workshops=(ws, CONFIG.workshops[1]))
    read = fleet.read_fleet(config, ws)
    assert read.excluded == {"carol"} and read.rows[1] == Row("carol", excluded=True)
    assert read.in_all("alice") and not read.in_all("carol")


@pytest.fixture
def layout(tmp_path):
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    fake_wheel(wheels / "zulip_agent_bridge-0.2.2-py3-none-any.whl")
    return actions.Layout(wheels=str(wheels), retired=str(tmp_path / "retired-slugs.txt"))


# ---------------------------------------------------------------------- through the bot


def with_channel(site):
    """botkit's Harvard entry, with its participants' channel."""
    text = site.config_path.read_text()
    line = f'out_dir = "{site.tmp}/ws/harvard-2026/out"\n'
    site.config_path.write_text(text.replace(line, line + "channel = 46\n", 1))


SYNC = """\
out = "roster sync: 1 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, 3 unchanged"
if os.environ.get("NOTHING"):
    print(out.replace("1 added", "0 added")); print("nothing to change")
    sys.exit(3 if DRY else 0)
print(out); print("+ dora  (Zulip user 77)")
print("dry run: nothing written" if DRY else "written")
"""


async def test_a_sync_with_nothing_to_change_is_a_success_with_no_plan(site):
    """#708: `☑`, never `❌`: no plan message, no approval message, an `unchanged` record (no
    `refused`, no `plan`), and the dry run's own words under the answer."""
    with_channel(site)
    fake(site, "admin/roster_sync.py", SYNC.replace('os.environ.get("NOTHING")', "True"))
    srv = await start(site)
    try:
        before = len(posts(site))
        plan = await request(srv, "!roster sync")
        assert plan.state == UNCHANGED and plan.note == "nothing to change, as its dry run says"
        assert not plan.hash and plan.plan_message is None and plan.approval_message is None
        said = posts(site)[before:]
        assert len(said) == 1, said  # the answer alone
        title = f"☑ **{plan.name}** · `!roster sync`: nothing to change, as its dry run says"
        assert said[0].startswith(f"{title}; no plan to approve\n"), said[0]
        assert "0 added" in said[0] and "\nnothing to change\n" in said[0] and "❌" not in said[0]
        assert re.search(r"\n`audit #\d+ · chain [0-9a-f]{12}`$", said[0]), said[0][-80:]
        mine = [r for r in records(site) if r.get("plan") == plan.name]
        assert [r["event"] for r in mine] == ["request", "unchanged"]
        assert (mine[1]["verb"], mine[1]["reason"]) == ("roster sync", plan.note)
        assert [c["dry"] for c in calls(site, "admin/roster_sync.py")] == [True]
    finally:
        await srv.close()


#: roster_sync.py's dry run when a departed row's holdings can't be checked and nothing else
#: changes (review of #726, 1): refused, exit 1, never "nothing to change".
UNCHECKED = """\
print("roster sync: 0 added, 0 renamed, 0 removed, 1 left the channel, 0 excluded, 3 unchanged")
print("= bob: left the channel (not in it, or deactivated), but what it holds can't be checked "
      "(EC2 said no): left alone; request !roster sync again")
print("refused: what bob holds can't be checked, so whether this sync has anything to change "
      "can't be told: request !roster sync again", file=sys.stderr)
print("nothing written", file=sys.stderr)
sys.exit(1)
"""


async def test_a_sync_whose_check_cant_tell_is_refused_never_unchanged(site):
    with_channel(site)
    fake(site, "admin/roster_sync.py", UNCHECKED)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster sync")
        assert plan.state == REFUSED
        assert plan.note == "the dry run failed: admin/roster_sync.py exited 1"
        said = posts(site)[-1]
        assert said.startswith(f"❌ {plan.name} refused: the dry run failed") and "☑" not in said
        assert "what bob holds can't be checked" in said
        assert [r["event"] for r in records(site) if r.get("plan") == plan.name] == [
            "request",
            "refused",
        ]
    finally:
        await srv.close()


async def test_a_sync_is_planned_approved_and_applied(site):
    with_channel(site)
    fake(site, "admin/roster_sync.py", SYNC)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster sync")
        assert plan.state == PENDING, plan.note
        assert "+ dora  (Zulip user 77)" in posts(site)[-2]
        await approve(srv, plan)
        await settle(srv)
        ran = calls(site, "admin/roster_sync.py")
        assert [c["dry"] for c in ran] == [True, True, False]  # the plan, the recheck, the apply
        changes = f"{site.paths.layout.runs}/{plan.name}/roster-sync.txt"  # the plan's own
        assert ran[-1]["argv"][-4:] == ["--sync", "46", "--changes", changes]
        assert all(c["argv"] == ran[-1]["argv"] + ["--dry-run"] for c in ran[:2])
        assert "written" in posts(site)[-1]
    finally:
        await srv.close()


#: roster_sync.py's `--remove` of the rows it is given, a line each (#1428)
REMOVE = """\
named = sys.argv[sys.argv.index("--remove") + 1 :]
for slug in [s for s in named if s != "--dry-run"]:
    print(f"roster remove: {slug} (...): excluded: ...")
print("dry run: nothing written" if DRY else "written: roster.csv")
"""


async def test_a_removal_of_several_rows_is_one_plan_and_one_approval(site):
    """#1428: `!roster remove carol bob`, as an organizer sends it: one plan, in roster order,
    one change approval with no phrase, and one run of the script for both rows at the plan and
    at the apply (hashed on its inputs: no dry run again at the recheck)."""
    fake(site, "admin/roster_sync.py", REMOVE)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster remove carol bob")
        assert plan.state == PENDING and plan.command == "!roster remove bob carol", plan.note
        assert plan.requirement == Requirement(CHANGE, 1, ()) and plan.targets == ("bob", "carol")
        shown = posts(site)[-2]
        each = "\nroster remove: bob (...): excluded: ...\nroster remove: carol (...): excluded"
        assert each in shown, shown  # each at a line's start, as A22's `edited` reads them
        await approve(srv, plan)
        await settle(srv)
        ran = calls(site, "admin/roster_sync.py")
        assert [c["dry"] for c in ran] == [True, False]  # the plan, the apply
        assert ran[0]["argv"][-4:] == ["--remove", "bob", "carol", "--dry-run"]
        assert ran[1]["argv"][-3:] == ["--remove", "bob", "carol"]
        result = posts(site)[-1]
        assert result.startswith(f"✅ **{plan.name}** · `!roster remove bob carol`"), result[:200]
        assert "\nroster remove: bob (...)" in result and "\nroster remove: carol (...)" in result
        assert result.count("written: ") == 1 and "dry run" not in result, result  # A22's check
    finally:
        await srv.close()


async def test_a_sync_whose_dry_run_changed_since_its_plan_is_stale(site):
    with_channel(site)
    fake(site, "admin/roster_sync.py", SYNC)
    srv = await start(site)
    try:
        plan = await request(srv, "!roster sync")
        fake(site, "admin/roster_sync.py", SYNC.replace("dora", "dora-2"))  # a late joiner
        await approve(srv, plan)
        await settle(srv)
        assert srv.store.get(plan.id).state == STALE
        assert "the dry run" in posts(site)[-1]
    finally:
        await srv.close()


async def test_roster_show_names_and_marks_excluded_rows(site):
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    roster.write_text(
        "slug,first_name,last_name,name,email,excluded\n"
        "alice,Alice,A,,alice@example.com,\n"
        "dora,,,Dora Zulip,dora@example.com,yes\n"
    )
    srv = await start(site)
    try:
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show", mid=5100))
        await settle(srv)
        text = posts(site)[-1]
        assert "Alice A" in text and "Dora Zulip" in text
        dora = next(line for line in text.splitlines() if line.startswith("dora"))
        assert dora.split()[1] == "excluded"  # beside the slug, where a phone shows it (#1081)
    finally:
        await srv.close()


async def test_roster_show_has_an_instance_column(site):
    """#1408, item 4: each row's `instance`, `-` for one without."""
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    roster.write_text(
        "slug,email,region,ip,instance\n"
        "alice,alice@example.com,us-west-2,198.51.100.1,i-0123456789abcdef0\n"
        "dora,dora@example.com,us-west-2,198.51.100.2,\n"
    )
    srv = await start(site)
    try:
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show", mid=5104))
        await settle(srv)
        table = [line.split() for line in posts(site)[-1].split("```")[1].splitlines()[1:]]
    finally:
        await srv.close()
    head, alice, dora = table
    assert head[6:9] == ["region", "instance", "ip"]
    assert alice[6:9] == ["us-west-2", "i-0123456789abcdef0", "198.51.100.1"]
    assert dora[6:9] == ["us-west-2", "-", "198.51.100.2"]


#: Cells that are no instance ID, the last two beginning with one (#1627)
CELLS = ("i-0123", "I-0123ABCD", "pasted-by-mistake", "203.0.113.5", "i-0123abcd9",
         "i-0123abcd i-0123abce")  # fmt: skip


async def test_an_instance_cell_that_is_no_instance_id_is_refused(site):
    """#1408, item 5: as every script refuses the roster (`aws_common.validate_row`), so does the
    bot, naming the row and not the cell; nothing is planned. Each form a script takes is taken."""
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    scripts = (Path(__file__).parents[2] / "workshop/aws/aws_common.py").read_text()
    assert f'INSTANCE_RE = re.compile(r"{actions._INSTANCE.pattern}", re.ASCII)' in scripts
    head = "slug,email,region,ip,instance\nbob,bob@example.com,us-west-2,,i-0123abcd\n"
    srv = await start(site)
    try:
        for n, cell in enumerate(CELLS):
            roster.write_text(f"{head}alice,alice@example.com,us-west-2,,{cell}\n")
            await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!stop bob", mid=5110 + n))
            await settle(srv)
            text = posts(site)[-1]
            assert "the instance of alice is no EC2 instance ID" in text and cell not in text
            assert text.endswith("nothing was done") and not srv.store.pending(
                bot_of(srv, HARVARD).user_id
            )
        roster.write_text(f"{head}alice,alice@example.com,us-west-2,,i-0123456789abcdef0\n")
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show", mid=5120))
        await settle(srv)
        assert "i-0123456789abcdef0" in posts(site)[-1]
    finally:
        await srv.close()


async def test_a_roster_longer_than_a_message_is_attached_whole(site):
    """#1081: a roster whose table the inline block cuts is attached whole as roster.txt, its
    every row and column, and the reply names it; the block is cut at a row's end."""
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    rows = [f"p-{i:02d},Participant,{i:02d},p-{i:02d}@example.com,,{'yes' if i % 2 else ''}"
            for i in range(60)]  # fmt: skip
    roster.write_text("slug,first_name,last_name,email,name,excluded\n" + "\n".join(rows) + "\n")
    srv = await start(site)
    try:
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show", mid=5101))
        await settle(srv)
        text = posts(site)[-1]
    finally:
        await srv.close()
    (attached,) = [v for k, v in site.realm.uploads.items() if k.endswith("roster.txt")]
    whole = attached.decode().split("\n")
    assert whole[0].split()[:3] == ["slug", "excluded", "zulip"]
    assert [line.split()[0] for line in whole[1:61]] == [f"p-{i:02d}" for i in range(60)]
    assert "the whole table, its 60 rows and every column, is [roster.txt](/user_uploads/" in text
    assert "*\n`!roster show <slug>` shows one row in full.\n" in text  # then the footer
    block = text.split("```")[1].split("\n")[1:-1]  # the fenced block's lines
    assert 1 < len(block) < 61 and block == whole[: len(block)]  # whole lines of the table


async def test_a_table_the_attachment_cap_cuts_is_not_called_whole(site):
    """#1218 (Codex on #1202): one 5,000-character name pads every one of 200 rows past the
    attachment's 1 MB cap, which cuts the table. The note says the attachment holds the table's
    first part, not every row, and not "rows": the cut, by bytes, can fall inside a cell (Codex
    on #1249); one under the cap is still the whole table (above). ORGANIZERS §3.1 quotes the
    note."""
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    rows = [f"p-{i:03d},{'Z' * 5000 if i == 7 else 'P'},p-{i:03d}@example.com" for i in range(200)]
    roster.write_text("slug,name,email\n" + "\n".join(rows) + "\n")
    srv = await start(site)
    try:
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show", mid=5103))
        await settle(srv)
        text = posts(site)[-1]
    finally:
        await srv.close()
    (attached,) = [v for k, v in site.realm.uploads.items() if k.endswith("roster.txt")]
    kept = [line.split()[0] for line in attached.decode().split("\n")[1:] if line.startswith("p-")]
    assert 0 < len(kept) < 200 and len(attached) <= 1_000_000
    assert "the whole table" not in text and "every row" not in text
    assert "first rows" not in text
    cut = "the table's first part, cut at 1 MB, of its 200 rows, is [roster.txt](/user_uploads/"
    assert cut in text
    note = re.search(r"\*Cut to fit: [^*]*\*", text)
    assert note is not None, text
    quote = re.sub(r"\]\(/user_uploads/[^)]*\)", "](…)", note.group())
    assert f"`{quote}`" in ORGANIZERS.read_text(), quote


async def test_a_row_with_a_line_too_long_to_show_is_attached_whole(site):
    """#1081: `!roster show <slug>` whose one line can't fit even alone shows the others and a
    note in its place, and attaches the row whole."""
    roster = site.tmp / "ws" / "harvard-2026" / "roster.csv"
    roster.write_text(f"slug,name,email\ndora,{'Z' * 5000},dora@example.com\n")
    srv = await start(site)
    try:
        await bot_of(srv, HARVARD).on_message(incoming(OLGA, "!roster show dora", mid=5102))
        await settle(srv)
        text = posts(site)[-1]
    finally:
        await srv.close()
    (attached,) = [v for k, v in site.realm.uploads.items() if k.endswith("dora.txt")]
    assert f"name: {'Z' * 5000}" in attached.decode()
    assert "\n[a line of 5,006 characters: in the attachment]\nemail: dora@example.com\n" in text
    assert "*Cut to fit: the whole of it is [dora.txt](/user_uploads/" in text
    assert "Z" * 50 not in text
