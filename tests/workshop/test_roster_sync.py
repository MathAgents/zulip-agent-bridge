"""`workshop/admin/roster_sync.py` (#627): the roster from the workshop's channel, against a fake
Zulip organization that shows addresses as each key sees them (`member_realm.MemberRealm`), and
`!roster remove`, `restore` and `rename`; then the rows it makes, downstream."""

from __future__ import annotations

import csv
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tomllib

import aws_common
import push_config
import push_waker
import pytest
import roster_sync as rs
import zulip_provision as zp
from admin_common import found as ac_found

from .member_realm import ADMINS, EVERYONE, MEMBERS, MODERATOR, MODERATORS, MemberRealm
from .member_realm import NOBODY as NO_ONE  # *Nobody*; `NOBODY` below is `--add`'s refusal
from .rosterlock import writes_locked
from .scope import with_scope
from .test_roster_import import UNREADABLE, beside, unreadable

PROVISIONER, DREW, LI, SOREN, OLGA, BOT, GONE = 150, 1234567, 12345678, 300, 103, 900, 301
CHANNEL = 55
SITE = "https://org.zulipchat.com"
KEY = "K" * 32
#: The kept fleet's roster, on the same server: Drew is `andrew-sutherland` there.
KEPT = "slug,first_name,last_name,email,zulip_user_id\nandrew-sutherland,Andrew,S,a@example.org,7\n"


class Ec2:
    """`roster_import.Checks.vm`: the instances tagged `participant=<tag>`, by region."""

    def __init__(self) -> None:
        self.tagged: set[tuple[str, str]] = set()
        self.fail = False

    def vm(self, tag: str, region: str) -> bool:
        if self.fail:
            raise RuntimeError("EC2 said no")
        return (tag, region) in self.tagged


@pytest.fixture
def realm() -> MemberRealm:
    org = MemberRealm()
    org.human(PROVISIONER, "zab-provisioner", "prov@example.org", role=MODERATOR)
    org.human(DREW, "Andrew Sutherland", "drew@example.edu")  # moderators may read it
    org.human(LI, "李明", "li@example.cn", visibility=ADMINS)  # hidden from the provisioner
    org.human(SOREN, "Søren  Kierkegaard-Østergård" + chr(0x200B), "soren@example.dk")
    org.human(OLGA, "Olga Organizer", "olga@example.org")
    org.bot(BOT, "Some bot", "some-bot@org.zulipchat.com", owner=PROVISIONER)
    org.human(GONE, "Gone Person", "gone@example.org", is_active=False)
    members = {PROVISIONER, DREW, LI, SOREN, OLGA, BOT, GONE}
    org.channel(CHANNEL, "Harvard Halloween", members)
    return org


@pytest.fixture
def ws(tmp_path):
    roster, out, kept = tmp_path / "roster.csv", tmp_path / "out", tmp_path / "kept.csv"
    out.mkdir()
    kept.write_text(KEPT)
    (tmp_path / "rc").write_text(f"[api]\nemail=prov@example.org\nkey={KEY}\nsite={SITE}\n")
    return {
        "roster": roster, "out": out, "kept": kept, "rc": tmp_path / "rc", "ec2": Ec2(),
        "more": [],  # more of the bot's flags: other workshops' rosters, `--retired` (#1534)
    }  # fmt: skip


def run(realm: MemberRealm, ws: dict, *mode: str, recheck: bool = True) -> int:
    """The script as the bot runs it: a sync's apply comes after its dry run (the runner's
    recheck at the apply's start), which writes the changes the apply compares (`--changes`);
    `recheck=False` runs the apply alone. An add's (#1534) likewise, with its own file."""
    planned = "--sync" in mode or "--add" in mode
    name = "roster-add.txt" if "--add" in mode else "roster-sync.txt"
    changes = ["--changes", str(ws["out"].parent / "P-1" / name)]
    argv = [
        "--roster", str(ws["roster"]), "--zuliprc", str(ws["rc"]), "--out-dir", str(ws["out"]),
        "--region", "us-east-2", "--tag", "workshop=harvard", "--tag", "zab-scope=mathagents",
        "--workshop-roster", f"nt-agents-2026={ws['kept']}", *ws["more"], *mode,
        *(changes if planned else []),
    ]  # fmt: skip
    if recheck and planned and "--dry-run" not in mode:
        run(realm, ws, *mode, "--dry-run")
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())
    return with_scope(rs.main, argv, admin=admin, checks=ws["ec2"])


def rows(ws: dict) -> dict[str, dict[str, str]]:
    with open(ws["roster"], newline="", encoding="utf-8") as f:
        return {r["slug"]: r for r in csv.DictReader(f)}


def write(ws: dict, text: str) -> None:
    ws["roster"].write_text(text)


# ----------------------------------------------------------------------------- the slugs


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("Andrew Sutherland", "andrew-sutherland"),
        ("Zoë Ångström", "zoe-angstrom"),  # NFKD's marks dropped
        ("Søren Kierkegaard-Østergård", "soren-kierkegaard-ostergard"),  # FOLD's letters
        ("Jörg Strauß", "jorg-strauss"),
        ("Łukasz Żółć", "lukasz-zolc"),
        ("  O'Brien,  Mary-Kate  (PhD) ", "o-brien-mary-kate-phd"),
        ("\uff21\uff22\uff23", "abc"),  # NFKD folds full-width letters
        ("李明", ""),  # no letter folds to ASCII: `p-<id>` (below)
        ("Αλέξανδρος", ""),
        ("Maximiliana Wilhelmina Hohenzollern-Sigmaringen", "maximiliana-wilhelmina"),  # at a -
        ("Abcdefghijklmnopqrstuvwxyzabcdefghij", "abcdefghijklmnopqrstuvwxyzabcdef"),  # no -
    ],
)
def test_the_base_slug_folds_cuts_and_trims(name, slug):
    assert rs.base_slug(name) == slug
    assert len(slug) <= 32


@pytest.mark.parametrize(
    ("name", "slug"),
    [
        ("李明", "p-42"),
        ("", "p-42"),
        ("All", "p-42"),  # a keyword of the admin commands
        ("Hold", "p-42"),
        ("Zab Spare 3", "p-42"),  # a spare's name
        ("Andrew Sutherland", "andrew-sutherland"),
    ],
)
def test_an_unusable_slug_is_the_user_id(name, slug):
    assert rs.slug_for(name, 42, lambda s: False) == slug


def test_a_taken_slug_takes_the_next_free_suffix_and_still_fits():
    taken = {"andrew-sutherland", "andrew-sutherland-2"}
    assert rs.slug_for("Andrew Sutherland", 1, taken.__contains__) == "andrew-sutherland-3"
    long = "Maximiliana Wilhelmina Hohenzollern Sigmaringen-Veringen"
    base = rs.base_slug(long)
    assert base == "maximiliana-wilhelmina"
    full = "abcdefghij-klmnopqrst-uvwxyzabcd"  # 32 characters: `-2` cuts it at a hyphen
    assert rs.slug_for(full, 1, {full}.__contains__) == "abcdefghij-klmnopqrst-2"
    assert rs.slug_for("x" * 40, 1, {"x" * 32}.__contains__) == "x" * 30 + "-2"
    assert rs.slug_for("李明", 7, {"p-7"}.__contains__) == "p-7-2"


# ------------------------------------------------------------------------------- the sync


def test_the_sync_adds_each_subscriber_but_the_provisioner_bots_and_the_deactivated(
    realm, ws, capsys
):
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out
    assert not ws["roster"].exists()  # a dry run writes nothing
    assert out.startswith("roster sync from #Harvard Halloween (channel 55): 7 subscribers; ")
    assert '"zab-provisioner" (user 150), whose key reads it, gets no row' in out
    assert "roster sync: 4 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded" in out
    # Drew: `andrew-sutherland` is the kept fleet's, on the same server
    # one line each, for a phone (review of #641, 4)
    assert (
        '+ andrew-sutherland-2  (Zulip user 1234567)  "Andrew Sutherland"  "drew@example.edu"'
        "  (andrew-sutherland is taken)\n" in out
    )
    # 李明 hides the address: Zulip's placeholder, said in its bracket (#1538), and a name that
    # folds to nothing
    assert (
        '+ p-12345678  (Zulip user 12345678)  "李明"  "user12345678@org.zulipchat.com"  (their '
        'address is hidden from "zab-provisioner": Zulip\'s placeholder instead)\n'
    ) in out
    # the name's double space and zero-width space are dropped
    assert '+ soren-kierkegaard-ostergard  (Zulip user 300)  "Søren Kierkegaard-Østergård"' in out
    assert "+ olga-organizer  (Zulip user 103)" in out  # organizers get rows too
    for absent in ("150)", "zab-provisioner  (", "Some bot", "Gone Person"):
        assert absent not in out.split("\n", 1)[1]
    assert "next, for the new rows: !launch, then !provision zulip" in out
    assert out.count("olga-organizer") == 1  # never repeated in `next`
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    written = rows(ws)
    assert list(written) == [
        "olga-organizer", "soren-kierkegaard-ostergard", "andrew-sutherland-2", "p-12345678",
    ]  # by user ID  # fmt: skip
    drew = written["andrew-sutherland-2"]
    assert (drew["zulip_user_id"], drew["name"], drew["email"]) == (
        "1234567", "Andrew Sutherland", "drew@example.edu",
    )  # fmt: skip
    assert written["p-12345678"]["email"] == "user12345678@org.zulipchat.com"
    assert drew["first_name"] == drew["last_name"] == drew["host"] == ""
    aws_common.read_roster(str(ws["roster"]))  # the scripts' own reader takes it


def test_the_apply_writes_only_the_changes_its_last_dry_run_listed(realm, ws, capsys):
    """Codex round 1 on #641: someone who joins after the apply's recheck (the runner's last
    dry run, whose list the approval's hash covers) is never added unapproved: the apply
    compares its own list with the one that dry run wrote, and writes nothing on a difference.
    Without that file, it refuses too."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    saved = (ws["out"].parent / "P-1" / "roster-sync.txt").read_text()
    assert "+ andrew-sutherland-2  (Zulip user 1234567)" in saved
    assert (ws["out"].parent / "P-1").stat().st_mode & 0o777 == 0o700
    realm.streams[CHANNEL]["subscribers"].add(OLGA)  # joins between the recheck and the apply
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 1
    err = capsys.readouterr().err
    assert "refused: the channel's subscribers or the roster changed since the plan" in err
    assert not ws["roster"].exists()
    realm.streams[CHANNEL]["subscribers"].discard(OLGA)
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 0  # as approved: written
    assert [r["zulip_user_id"] for r in rows(ws).values()] == [str(DREW)]
    (ws["out"].parent / "P-1" / "roster-sync.txt").unlink()
    realm.streams[CHANNEL]["subscribers"].add(OLGA)
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 1
    assert "refused: the approved changes:" in capsys.readouterr().err


def test_a_sync_needs_its_changes_file_and_nothing_else_takes_one(realm, ws, capsys):
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())
    base = ["--roster", str(ws["roster"]), "--zuliprc", str(ws["rc"]), "--out-dir", str(ws["out"])]
    assert with_scope(rs.main, [*base, "--sync", "55"], admin=admin, checks=ws["ec2"]) == 2
    assert (
        with_scope(
            rs.main, [*base, "--remove", "x", "--changes", "f"], admin=admin, checks=ws["ec2"]
        )
        == 2
    )
    assert "--sync and --changes go together" in capsys.readouterr().err


def test_an_address_the_scripts_refuse_takes_zulips_placeholder(realm, ws, capsys):
    """Review of #641 (1, blocking): Zulip takes `mary.o'brien@uni.example.edu`, the scripts' e-mail
    rule doesn't. One such subscriber must not refuse the whole sync: their row takes Zulip's
    placeholder, as for a hidden address, and is linked by its ID; the plan says so."""
    realm.human(401, "Mary O'Brien", "mary.o'brien@uni.example.edu")  # moderators may read it
    # everyone's, so Zulip's `email` is the address too
    realm.human(402, "Seán O'Neill", "sean.o'neill@uni.example.ie", visibility=1)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, 401, 402}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    out = capsys.readouterr().out
    placeholder = "their address is not one the scripts take: a placeholder address instead"
    mary = '+ mary-o-brien  (Zulip user 401)  "Mary O\'Brien"  "user401@org.zulipchat.com"'
    assert f"{mary}  ({placeholder})\n" in out
    assert '+ sean-o-neill  (Zulip user 402)  "Seán O\'Neill"  "user402@org.zulipchat.com"' in out
    written = rows(ws)
    assert written["mary-o-brien"]["email"] == "user401@org.zulipchat.com"
    assert written["andrew-sutherland-2"]["email"] == "drew@example.edu"
    aws_common.read_roster(str(ws["roster"]))  # every script's reader takes it


@pytest.mark.parametrize("what", ["bot", "sandbox", "out"])
def test_a_new_rows_slug_skips_one_something_is_named_after(realm, ws, capsys, what):
    """Review of #641 (3): a slug free in every roster, but with a bot, a sandbox or an
    `out/<slug>/` of its name, would hand its new row what is there: it takes `-2`."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA}
    if what == "bot":
        realm.bot(901, "Claude · olga-organizer", "c-olga@org.zulipchat.com", owner=PROVISIONER)
    elif what == "sandbox":
        realm.channel(78, "olga-organizer-sandbox", set(), invite_only=False)
    else:
        (ws["out"] / "olga-organizer").mkdir()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert "+ olga-organizer-2  (Zulip user 103)" in capsys.readouterr().out


def test_a_subscribed_bot_the_bulk_listing_leaves_out_keeps_its_name_taken(realm, ws, capsys):
    """#1449 item 5: another owner's bot, subscribed, is read alone, since `GET /users` leaves it
    out; the slug it is named after is taken, as when it is listed, and it gets no row."""
    realm.bot(901, "Claude · olga-organizer", "c-olga@org.zulipchat.com", owner=DREW)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA, 901}
    outs = []
    for unlisted in (set(), {901}):
        realm.unlisted = unlisted
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
        outs.append(capsys.readouterr().out)
    assert "+ olga-organizer-2  (Zulip user 103)" in outs[0] and outs[0] == outs[1]
    assert outs[0].count("\n+ ") == 1


@pytest.mark.parametrize("how", UNREADABLE)
def test_a_new_rows_slug_whose_out_path_cant_be_read_counts_as_taken(realm, ws, capsys, how):
    """#1587 item 7: a loop at `out/<slug>` read as a free slug (`Path.exists`), whose keys
    `!provision zulip` could then not write. It counts as taken, and the `+` line says why, a
    suffix's own path likewise; `!roster rename` to it is refused. A file there, or a directory
    of mode 0, exists: taken with no more said, as before."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA}
    with unreadable(ws["out"] / "olga-organizer", how), unreadable(ws["out"] / "olga", how):
        if how == "a loop":
            (ws["out"] / "olga-organizer-2").symlink_to(ws["out"] / "olga-organizer-2")
        assert run(realm, ws, "--sync", str(CHANNEL)) == 0
        lines = [x for x in capsys.readouterr().out.splitlines() if x.startswith("+ ")]
        (line,) = set(lines)  # the dry run's and the apply's alike
        (slug,) = rows(ws)
        assert run(realm, ws, "--rename", slug, "olga") == 1
        err = capsys.readouterr().err
    start, _, note = line.partition('"olga@example.org"  ')
    assert start == f'+ {slug}  (Zulip user 103)  "Olga Organizer"  '
    if how != "a loop":
        assert (slug, note) == ("olga-organizer-2", "(olga-organizer is taken)")
        assert "refused: olga: something is named after it already" in err
        return
    assert slug == "olga-organizer-3" and note.count(" counts as taken: ") == 2
    assert note.startswith(
        "(olga-organizer counts as taken: out/olga-organizer/ can't be read ([Errno "
    )
    assert "; olga-organizer-2 counts as taken: out/olga-organizer-2/ can't be read (" in note
    assert note.endswith("), which a deployer repairs on the server)")
    assert err.startswith("refused: olga: what is named after it can't be checked: [Errno ")
    assert err.endswith(f": {rs.REPAIR.format('it')}\nnothing written\n")


@pytest.mark.parametrize("how", UNREADABLE)
def test_an_out_directory_that_cant_be_read_refuses_a_new_row(realm, ws, capsys, monkeypatch, how):
    """#1587 item 7: `out/` itself a file, a loop, or one the script can't search: no slug's
    path can be read, and the sync and `!roster add` refuse the row and say why. On Python 3.12
    `Path.exists` raised `PermissionError`, a traceback; from 3.14 every slug read as free. One
    path is tried for each new subscriber, not 9,999 (Codex round 1 on #1621)."""
    tried = []
    monkeypatch.setattr(rs, "found", lambda path: tried.append(path.name) or ac_found(path))
    write(ws, "slug,email,zulip_user_id\n")
    ws["kept"].write_text(OTHER + f"olga,o@example.org,{OLGA},,,{INSTANCE},,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, SOREN, OLGA}
    ws["out"].rmdir()
    with unreadable(ws["out"], how):
        for mode, uid in (
            (["--sync", str(CHANNEL)], SOREN), (["--add", "olga", str(CHANNEL)], OLGA),
        ):  # fmt: skip
            assert run(realm, ws, *mode, "--dry-run") == 1, mode
            out, err = capsys.readouterr()
            said = f"refused: user {uid}: out/ can't be read ([Errno "
            assert out == "" and err.startswith(said), mode
            assert err.endswith(f"): {rs.REPAIR.format('it')}\nnothing written\n"), mode
        assert tried == ["soren-kierkegaard-ostergard", "olga-organizer"]
    assert rows(ws) == {}


def test_a_recorded_github_invitation_alone_holds_the_row(realm, ws, capsys):
    """Review of #641 (3): `github_invite` alone, as `provision_repos.py` records it."""
    write(ws, "slug,email,zulip_user_id,github_invite\nbob,bob@example.org,999,bob-gh\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out
    assert "= bob: left the channel (not in it, or deactivated), but provision_repos.py ran" in out


def test_the_write_is_under_the_rosters_lock(realm, ws, monkeypatch):
    """#1406: from the check that the file is the one read to the write, to its end."""
    seen = writes_locked(monkeypatch, rs)
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert seen == [True]


def test_a_roster_changed_during_the_run_is_never_overwritten(realm, ws, capsys, monkeypatch):
    """Review of #641 (3): the roster is written only if it is still the file this run read."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    real = rs.edit_row

    def meanwhile(rows, *args):
        said = real(rows, *args)
        with open(ws["roster"], "a", encoding="utf-8") as f:
            f.write("\n")  # another writer, between this run's read and its write
        return said

    monkeypatch.setattr(rs, "edit_row", meanwhile)
    before = ws["roster"].read_text()
    capsys.readouterr()
    assert run(realm, ws, "--remove", "olga-organizer") == 1
    assert "refused: the roster changed during this run; nothing written" in capsys.readouterr().err
    assert ws["roster"].read_text() == before + "\n"
    assert not rows(ws)["olga-organizer"].get("excluded")


def test_a_new_row_duplicating_another_rows_address_refuses_the_sync(realm, ws, capsys):
    """Review of #641 (3): `check_duplicates` over the new roster. An old row, linked to
    another user, keeps Drew's address: one address on two rows is refused, nothing written."""
    write(ws, "slug,email,zulip_user_id,host\nold,drew@example.edu,999,ws-old\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
    assert "refused: duplicate email" in capsys.readouterr().err


@pytest.mark.parametrize("who", ["bot", "deactivated"])
def test_an_id_of_a_bot_or_a_deactivated_user_is_never_linked(realm, who):
    """Review of #641 (3): `match_rows`' ID link takes an active human alone; a row recording a
    bot's or a deactivated user's ID, whose e-mail binds nobody, stays refused."""
    if who == "bot":
        uid = BOT
    else:
        uid = GONE
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())
    row = {"slug": "x", "email": "nobody@example.org", "zulip_user_id": str(uid)}
    (report,) = zp.match_rows([row], admin.users(), None, no_rebind=True)
    assert report.blocked and report.matched == "kept" and report.user_id == uid
    assert report.notes[0].startswith("binding changed: refused")


def test_the_provisioner_never_gets_a_row(realm, ws, capsys):
    """The review on #627: `zab-provisioner` is a Moderator user in the channel, not a
    bot: the key that reads the channel is left out by its own `users/me`."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert [r["zulip_user_id"] for r in rows(ws).values()] == [str(DREW)]
    assert "zab-provisioner" not in "".join(ws["roster"].read_text())


def test_a_second_sync_with_nothing_to_change_says_so(realm, ws, capsys):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    before = ws["roster"].read_text()
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out
    assert "roster sync: 0 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, 4 un" in out
    assert "nothing to change" in out
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0  # an apply that finds none: exit 0
    assert ws["roster"].read_text() == before


def test_a_row_is_matched_by_its_id_and_its_name_and_e_mail_refreshed(realm, ws, capsys):
    """Drew changes his name and his address in Zulip: the row stays his, by its ID; `name` and
    `email` follow Zulip (#1629), each on a line of its own, and nothing else changes."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.users[DREW]["full_name"] = "Drew Sutherland"
    realm.users[DREW]["email"] = "drew@new.example.org"
    before = rows(ws)
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "roster sync: 0 added, 1 renamed, 0 removed, 0 left the channel, 0 excluded, 3 unchanged, "
        "0 with a VM elsewhere, 1 with a new e-mail",
        '~ andrew-sutherland-2: name "Andrew Sutherland" -> "Drew Sutherland"',
        '~ andrew-sutherland-2: e-mail "drew@example.edu" -> "drew@new.example.org"',
        "dry run: nothing written",
    ]
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    new = {"name": "Drew Sutherland", "email": "drew@new.example.org"}
    before["andrew-sutherland-2"] |= new
    assert rows(ws) == before


def test_a_legacy_row_without_an_id_is_matched_by_its_email(realm, ws, capsys):
    """A CSV's row: its e-mail is Drew's address. Its name is set; its ID stays unset (the
    provisioning binds it), and no row is added for Drew."""
    write(ws, "slug,first_name,last_name,email\ndrew,Andrew,Sutherland,DREW@example.edu\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    out = capsys.readouterr().out
    assert '~ drew: name "" -> "Andrew Sutherland"' in out and "0 added" in out
    assert "drew: e-mail" not in out  # matched by it, so the same but for its case (#1629)
    drew = rows(ws)["drew"]
    assert (drew["zulip_user_id"], drew["name"]) == ("", "Andrew Sutherland")
    assert drew["email"] == "DREW@example.edu"


#: The end of a held row with no VM in the roster and no host (#1587, the case table's row 3)
NO_VM = (
    "!retire {} unsynced, unless retired already (no VM in the roster: any VM its plan finds with "
    "its tag goes too, unsynced)"
)
#: The way on where `out/` can't be read (#1587 item 8)
REPAIR = "a deployer repairs out/ on the server first, then request {} again"
ROWS = "slug,email,zulip_user_id,host,ip,zulip_channel_id,repo_status,excluded\n"


@pytest.mark.parametrize(
    ("cells", "setup", "held"),
    [
        (",,,,", None, None),  # nothing: removed
        ("ws-bob,198.51.100.2,,,", None, "it has a VM (ws-bob)"),
        ("ws-bob,,,,", None, "it keeps its host (ws-bob), with no VM in the roster"),  # #1545
        # its host kept, its VM still there (launch.py's `_forget_stale`): the same words, which
        # say what the roster records (Codex on #1554)
        ("ws-bob,,,,", "ec2", "it keeps its host (ws-bob), with no VM in the roster"),
        (",,,,", "ec2", "a VM tagged participant=bob is in us-east-2"),
        (",,,,", "key", "its claude bot's key is in out/bob/"),
        (",,,,", "bot", "a bot named Codex · bob exists"),
        (",,,,", "sandbox", "#bob-sandbox exists"),
        (",,77,,", None, "its sandbox is recorded (zulip_channel_id 77)"),
        (",,,ok,", None, "provision_repos.py ran for it: its repository may hold work"),
        (",,,,", "ec2 fails", "what it holds can't be checked (EC2 said no)"),
    ],
)
def test_someone_who_left_is_removed_only_if_nothing_is_provisioned(
    realm, ws, capsys, cells, setup, held
):
    write(ws, ROWS + f"bob,bob@example.org,999,{cells}\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER}
    if setup == "ec2":
        ws["ec2"].tagged.add(("bob", "us-east-2"))
    elif setup == "ec2 fails":
        ws["ec2"].fail = True
    elif setup == "key":
        (ws["out"] / "bob").mkdir()
        (ws["out"] / "bob" / "claude.zuliprc").write_text("[api]\n")
    elif setup == "bot":
        realm.bot(901, "Codex · bob", "codex-bob-bot@org.zulipchat.com", owner=PROVISIONER)
    elif setup == "sandbox":
        realm.channel(77, "bob-sandbox", {901}, invite_only=False)
    dry = run(realm, ws, "--sync", str(CHANNEL), "--dry-run")
    planned = capsys.readouterr()
    code = run(realm, ws, "--sync", str(CHANNEL))
    out = capsys.readouterr().out
    if held is None:
        assert dry == code == 0 and "- bob: not in the channel, and nothing is provisioned" in out
        assert rows(ws) == {}
        return
    # `!retire` takes a row with no `ip` or `instance` only `unsynced` (#1545, #1587)
    end = f"its end is the organizers' ({NO_VM.format('bob')})"
    if "198.51.100.2" in cells:
        end = "its end is the organizers' (!retire)"
    elif cells == "ws-bob,,,,":
        end = (
            "its end is the organizers' (!retire bob unsynced, unless retired already: approve "
            "it only if its plan finds no VM for bob)"
        )
    elif setup == "ec2 fails":  # it may hold nothing: no end is named (#1587)
        end = "request !roster sync again"
    assert (
        f"= bob: left the channel (not in it, or deactivated), but {held}: left alone; {end}\n"
    ) in out
    assert list(rows(ws)) == ["bob"]
    if setup == "ec2 fails":  # #708: a check that can't tell never ends in "nothing to change"
        assert dry == code == 1 and "nothing to change" not in planned.out
        way = "request !roster sync again"
        assert f"refused: {rs.UNCHECKED.format('bob', way)}\n" in planned.err
    else:
        assert (dry, code) == (rs.NOTHING, 0) and "nothing to change" in planned.out


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
@pytest.mark.parametrize("how", ["mode 0", "a symlink loop"])
def test_keys_that_cant_be_read_keep_the_row(realm, ws, capsys, how):
    """The review of #1583, N1: `roster_import.found` fails closed where `Path.exists` read no
    key, an `out/<slug>/` it can't search (from Python 3.14) and a key path that is a symlink
    loop (on every Python): the sync keeps a departed row and says so, and `!roster remove`
    and `!roster rename` refuse it."""
    write(ws, ROWS + "bob,bob@example.org,999,,,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER}
    keys = ws["out"] / "bob"
    keys.mkdir()
    if how == "mode 0":
        keys.chmod(0)
    else:
        (keys / "codex.zuliprc").symlink_to(keys / "codex.zuliprc")
    try:
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
        said = capsys.readouterr()
        assert "= bob: left the channel (not in it, or deactivated), but what it holds can't " \
            "be checked (" in said.out  # fmt: skip
        way = REPAIR.format("!roster sync")
        assert f"refused: {rs.UNCHECKED.format('bob', way)}" in said.err
        for mode in (["--remove", "bob"], ["--rename", "bob", "bob2"]):
            assert run(realm, ws, *mode, "--dry-run") == 1, mode
            assert "refused: bob: what it holds can't be checked: " in capsys.readouterr().err
    finally:
        keys.chmod(0o700)
    assert list(rows(ws)) == ["bob"]


@pytest.mark.parametrize("how", UNREADABLE)
@pytest.mark.parametrize("where", ["bob", "Bob"])
def test_a_key_directory_that_cant_be_read_keeps_the_row(realm, ws, capsys, where, how):
    """#1587, through `holds`: `out/<slug>/`, or the legacy `out/<login>/`, that can't be read
    keeps a departed row in the sync, and refuses `!roster remove` and `!roster rename`, where
    main read a loop and a file as missing and the row as holding nothing (as the import:
    `test_roster_import.test_a_key_directory_that_cant_be_read_refuses`)."""
    write(ws, ROWS.replace(",host", ",github,host") + "bob,bob@example.org,999,Bob,,,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER}
    if where == "bob":
        beside(ws["out"], "Bob")  # main fell back to it from `out/bob/`
    with unreadable(ws["out"] / where, how):
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
        said = capsys.readouterr()
        assert "= bob: left the channel (not in it, or deactivated), but what it holds can't " \
            "be checked ([Errno " in said.out  # fmt: skip
        # asking again can't help before the repair, and it may hold nothing: no end (item 8)
        assert f"): left alone; {REPAIR.format('!roster sync')}\n" in said.out
        way = REPAIR.format("!roster sync")
        assert f"refused: {rs.UNCHECKED.format('bob', way)}\n" in said.err
        for mode in (["--remove", "bob"], ["--rename", "bob", "bob2"]):
            assert run(realm, ws, *mode) == 1, mode
            said = capsys.readouterr().err
            assert "refused: bob: what it holds can't be checked: [Errno " in said, mode
            assert f": {REPAIR.format('it')}\nnothing written\n" in said, mode
    assert list(rows(ws)) == ["bob"] and not rows(ws)["bob"]["excluded"]


def test_one_row_to_repair_puts_the_repair_first_for_all(realm, ws, capsys):
    """#1587 item 8: two departed rows, one that EC2 can't tell, one whose `out/` path is a
    loop: each `=` line has its own way on, and the refusal the repair, whatever their order."""
    write(ws, ROWS + "al,al@example.org,998,,,,,\nbob,bob@example.org,999,,,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER}
    ws["ec2"].fail = True
    with unreadable(ws["out"] / "bob", "a loop"):
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
    out, err = capsys.readouterr()
    assert "(EC2 said no): left alone; request !roster sync again\n" in out
    way = REPAIR.format("!roster sync")
    assert f"): left alone; {way}\n" in out
    assert err == f"refused: {rs.UNCHECKED.format('al, bob', way)}\nnothing written\n"
    for mode in (["--remove", "al"], ["--rename", "al", "al2"]):  # EC2's alone: no repair named
        assert run(realm, ws, *mode) == 1, mode
        said = "refused: al: what it holds can't be checked: EC2 said no\nnothing written\n"
        assert capsys.readouterr().err == said, mode


def test_holds_reads_a_kinds_key_before_a_bot_of_its_name(tmp_path):
    """#1561: `holds` takes `roster_import.on_zulip`'s first finding, in main's order: a
    kind's key before a bot of its name, the recorded sandbox before a channel of its name.
    A provisioned row has both, and is held by its key, in main's words."""
    (tmp_path / "bob").mkdir()
    (tmp_path / "bob" / "codex.zuliprc").write_text("[api]\n")
    names = frozenset({"codex · bob", "claude · bob"}), [{"stream_id": 9, "name": "bob-sandbox"}]
    row = {"slug": "bob", "zulip_channel_id": "9"}
    assert list(rs.on_zulip(row, tmp_path, names)) == [
        (True, "its codex bot's key is in out/bob/"),
        (False, "a bot named Claude · bob exists"),
        (True, "its sandbox is recorded (zulip_channel_id 9)"),
    ]
    view = rs.View({"user_id": 1}, *names)
    held = rs.holds(row, view, tmp_path, None, "us-west-2")
    assert held == "its codex bot's key is in out/bob/"


def test_an_unchecked_row_beside_other_changes_still_plans(realm, ws, capsys):
    """Review of #726 (1): only a sync with nothing else to change is refused for a row whose
    holdings can't be checked; one with an addition is planned, the row left alone."""
    write(ws, ROWS + "bob,bob@example.org,999,,,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, SOREN}
    ws["ec2"].fail = True
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out
    assert "+ soren-kierkegaard-ostergard  (Zulip user 300)" in out
    assert "= bob: left the channel (not in it, or deactivated), but what it holds can't" in out


def test_a_deactivated_member_counts_as_gone(realm, ws, capsys):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.users[SOREN]["is_active"] = False
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert "- soren-kierkegaard-ostergard: not in the channel" in capsys.readouterr().out
    assert "soren-kierkegaard-ostergard" not in rows(ws)


def test_an_excluded_row_survives_later_syncs_and_comes_back_when_restored(realm, ws, capsys):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert run(realm, ws, "--remove", "olga-organizer", "--dry-run") == 0
    assert rows(ws)["olga-organizer"].get("excluded", "") == ""  # a dry run writes nothing
    assert run(realm, ws, "--remove", "olga-organizer") == 0
    out = capsys.readouterr().out
    assert 'roster remove: olga-organizer ("Olga Organizer"): excluded' in out
    assert rows(ws)["olga-organizer"]["excluded"] == "yes"
    realm.users[OLGA]["full_name"] = "Olga O."
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out
    assert "x olga-organizer: excluded (!roster remove): not added again" in out
    assert "1 excluded, 3 unchanged" in out and "+ " not in out
    realm.streams[CHANNEL]["subscribers"].discard(OLGA)  # gone, but excluded: kept, listed
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert "x olga-organizer" in capsys.readouterr().out
    realm.streams[CHANNEL]["subscribers"].add(OLGA)
    assert run(realm, ws, "--restore", "olga-organizer") == 0
    assert rows(ws)["olga-organizer"]["excluded"] == ""
    assert run(realm, ws, "--restore", "olga-organizer") == 1  # not excluded any more
    assert "not excluded: nothing to restore" in capsys.readouterr().err
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert '~ olga-organizer: name "Olga Organizer" -> "Olga O."' in capsys.readouterr().out


def test_remove_and_rename_are_refused_once_anything_is_provisioned(realm, ws, capsys):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    data = list(csv.DictReader(io.StringIO(ws["roster"].read_text())))
    for row in data:
        if row["slug"] == "olga-organizer":
            row["ip"], row["host"] = "198.51.100.9", "ws-olga-organizer"
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(data[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(data)
    write(ws, buffer.getvalue())
    capsys.readouterr()
    for mode in (["--remove", "olga-organizer"], ["--rename", "olga-organizer", "olga"]):
        assert run(realm, ws, *mode, "--dry-run") == 1, mode
        err = capsys.readouterr().err
        assert "it is refused: it has a VM (ws-olga-organizer); its end is !retire's" in err
    # #1545: torn down (`!teardown`, `!retire`), it keeps its host, and the refusal stands
    write(ws, buffer.getvalue().replace("198.51.100.9", ""))
    for mode in (["--remove", "olga-organizer"], ["--rename", "olga-organizer", "olga"]):
        assert run(realm, ws, *mode, "--dry-run") == 1, mode
        assert (
            "it is refused: it keeps its host (ws-olga-organizer), with no VM in the roster; its "
            "end is !retire olga-organizer unsynced, unless retired already: approve it only if "
            "its plan finds no VM for olga-organizer\n"
        ) in capsys.readouterr().err
    assert rows(ws)["olga-organizer"]["slug"] == "olga-organizer"


#: `--remove`'s line for olga-organizer, as #627 wrote it: the docs and runbooks quote it.
OLGA_REMOVED = (
    'roster remove: olga-organizer ("Olga Organizer"): excluded: !roster sync won\'t add it '
    "again, and `all` leaves it out; nothing is provisioned for it. !roster restore "
    "olga-organizer brings it back"
)


def test_one_slug_prints_what_it_always_did(realm, ws, capsys):
    """#1428, criterion 5: the list form leaves one slug's output as it was, word for word:
    its dry run, its apply and its refusal."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    capsys.readouterr()
    assert run(realm, ws, "--remove", "olga-organizer", "--dry-run") == 0
    assert capsys.readouterr() == (f"{OLGA_REMOVED}\ndry run: nothing written\n", "")
    assert run(realm, ws, "--remove", "olga-organizer") == 0
    kept = f"{ws['roster']} (the previous one is {ws['roster']}.bak)"
    assert capsys.readouterr() == (f"{OLGA_REMOVED}\nwritten: {kept}\n", "")
    assert run(realm, ws, "--remove", "olga-organizer", "--dry-run") == 1
    said = "refused: olga-organizer: excluded already: nothing to change\nnothing written\n"
    assert capsys.readouterr() == ("", said)


def test_several_rows_are_removed_and_restored_in_one_write(realm, ws, capsys, monkeypatch):
    """#1428: `--remove a b` and `--restore a b`, a line each, one row's, then one write of
    the roster, with its `.bak`. A flag given twice adds its slugs to the first's."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    writes = []
    real = rs.write_roster
    monkeypatch.setattr(rs, "write_roster", lambda *a: writes.append(a[0]) or real(*a))
    two = ["olga-organizer", "p-12345678"]
    capsys.readouterr()
    assert run(realm, ws, "--remove", *two, "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == OLGA_REMOVED and out[2:] == ["dry run: nothing written"], out
    assert out[1].startswith('roster remove: p-12345678 ("李明"): excluded: !roster sync won')
    assert out[1].endswith("!roster restore p-12345678 brings it back") and writes == []
    before = ws["roster"].read_text()
    assert run(realm, ws, "--remove", two[0], "--remove", two[1]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == OLGA_REMOVED and out[1].startswith("roster remove: p-12345678 (")
    assert len(out) == 3 and out[2].startswith(f"written: {ws['roster']} (")
    assert [s for s, r in rows(ws).items() if r["excluded"] == "yes"] == two
    assert writes == [str(ws["roster"])]  # once
    assert (ws["roster"].parent / "roster.csv.bak").read_text() == before
    assert run(realm, ws, "--restore", *two) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split(" (")[0] for line in out[:2]] == [f"roster restore: {s}" for s in two]
    assert not any(r["excluded"] for r in rows(ws).values()) and len(writes) == 2


def test_a_list_with_a_bad_row_writes_nothing_and_names_every_bad_row(realm, ws, capsys):
    """#1428, criterion 3: a row named twice, one not in the roster, one excluded already and
    one with anything provisioned refuse the whole run, at the dry run and at apply, each on a
    `refused:` line of its own with its own reason; the rows that could go print nothing."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert run(realm, ws, "--remove", "andrew-sutherland-2") == 0
    (ws["out"] / "soren-kierkegaard-ostergard").mkdir()
    (ws["out"] / "soren-kierkegaard-ostergard" / "codex.zuliprc").write_text("[api]\n")
    before = ws["roster"].read_text()
    capsys.readouterr()
    named = ["olga-organizer", "soren-kierkegaard-ostergard", "nobody", "andrew-sutherland-2",
             "olga-organizer", "p-12345678"]  # fmt: skip
    for dry in (["--dry-run"], []):
        assert run(realm, ws, "--remove", *named, *dry) == 1
        out, err = capsys.readouterr()
        assert out == "" and err.splitlines() == [
            "refused: soren-kierkegaard-ostergard: excluding it is refused: its codex bot's key "
            "is in out/soren-kierkegaard-ostergard/; its end is "
            + NO_VM.format("soren-kierkegaard-ostergard"),
            "refused: nobody: no such row in the roster",
            "refused: andrew-sutherland-2: excluded already: nothing to change",
            "refused: olga-organizer: named twice",
            "nothing written",
        ], err
        assert ws["roster"].read_text() == before
    assert run(realm, ws, "--restore", "andrew-sutherland-2", "olga-organizer", "--dry-run") == 1
    assert capsys.readouterr().err == (
        "refused: olga-organizer: not excluded: nothing to restore\nnothing written\n"
    )


def test_restore_clears_the_mark_whatever_the_row_holds(realm, ws, capsys):
    """#1433 item 2: `--restore` checks a row's mark alone, never what it holds (the module
    doc, ADMIN §2.2): two rows excluded, a VM tagged with one of them since, both restored in
    one run. A `--remove` of that row now is refused: the check is live, and restore skips it."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    two = ["olga-organizer", "p-12345678"]
    assert run(realm, ws, "--remove", *two) == 0
    ws["ec2"].tagged.add(("p-12345678", "us-east-2"))
    capsys.readouterr()
    assert run(realm, ws, "--restore", *two) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split(" (")[0] for line in out[:2]] == [f"roster restore: {s}" for s in two]
    assert not any(r["excluded"] for r in rows(ws).values())
    assert run(realm, ws, "--remove", "p-12345678", "--dry-run") == 1
    held = "a VM tagged participant=p-12345678 is in us-east-2"
    assert f"refused: p-12345678: excluding it is refused: {held}" in capsys.readouterr().err


def append(roster: pathlib.Path, slug: str) -> subprocess.CompletedProcess:
    """A22's `APPEND` (#1433) as zab-admin runs it on the rig (`python3 -I -c`), on `roster`."""
    from e2e.admin.test_scenarios_5_roster_sync import APPEND

    literal = '"/var/lib/zab-admin/ws/zab-admin-e2e2/roster.csv"'
    assert APPEND.count(literal) == 1  # the whole literal, so any path reads back (Codex)
    script = APPEND.replace(literal, repr(str(roster)))
    return subprocess.run(  # noqa: S603 - A22's own fixed script
        [sys.executable, "-I", "-c", script, slug], capture_output=True, text=True, timeout=60,
        cwd=roster.parent,
    )  # fmt: skip


def test_a22s_second_row_is_excluded_and_restored_with_the_first_then_synced_away(
    realm, ws, capsys
):
    """#1433 item 1, offline: A22's `APPEND` on a roster the sync wrote, then A22's list steps
    with the real script (not its rename, nor its subscriber's leaving). The row it appends has
    no Zulip ID and an address that is nobody's: it and another row are excluded, then
    restored, in one run each; the sync between lists both excluded and changes nothing; a sync
    then removes the appended row alone, which no subscriber matches and nothing was made for.
    `APPEND` keeps the file's mode and refuses a second row or another slug."""
    from e2e.admin.test_scenarios_5_roster_sync import EXTRA

    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    ws["roster"].chmod(0o640)
    before = list(rows(ws))
    done = append(ws["roster"], EXTRA)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == [*before, EXTRA] == list(rows(ws))
    extra = rows(ws)[EXTRA]
    assert (extra["email"], extra["zulip_user_id"]) == (f"{EXTRA}@example.invalid", "")
    assert stat.S_IMODE(ws["roster"].stat().st_mode) == 0o640
    assert sorted(p.name for p in ws["roster"].parent.glob("roster.csv.*")) == []  # no temp
    assert append(ws["roster"], EXTRA).returncode == 1  # once
    assert append(ws["roster"], "olga-organizer").returncode == 2  # EXTRA alone
    two = ["olga-organizer", EXTRA]
    capsys.readouterr()
    assert run(realm, ws, "--remove", *two) == 0
    out = capsys.readouterr().out.splitlines()
    assert [line.split(" (")[0] for line in out[:2]] == [f"roster remove: {s}" for s in two]
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out
    assert "0 removed, 0 left the channel, 2 excluded" in out
    for slug in two:
        assert f"x {slug}: excluded (!roster remove): not added again" in out
    assert run(realm, ws, "--restore", *two) == 0
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    out = capsys.readouterr().out
    assert f"- {EXTRA}: not in the channel, and nothing is provisioned for it: removed" in out
    assert "0 added, 0 renamed, 1 removed" in out and EXTRA not in rows(ws)


def test_the_apply_checks_every_row_again_and_writes_none_if_one_fails(realm, ws, capsys):
    """#1428, criterion 3: a row provisioned between the plan's dry run and the apply (a bot's
    key in out/) refuses the apply: no row is excluded, not even the others."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    two = ["olga-organizer", "p-12345678"]
    assert run(realm, ws, "--remove", *two, "--dry-run") == 0
    (ws["out"] / "p-12345678").mkdir()
    (ws["out"] / "p-12345678" / "claude.zuliprc").write_text("[api]\n")
    before = ws["roster"].read_text()
    capsys.readouterr()
    assert run(realm, ws, "--remove", *two) == 1
    out, err = capsys.readouterr()
    assert out == "" and err == (
        "refused: p-12345678: excluding it is refused: its claude bot's key is in "
        f"out/p-12345678/; its end is {NO_VM.format('p-12345678')}\nnothing written\n"
    )
    assert ws["roster"].read_text() == before
    assert not any(r.get("excluded") for r in rows(ws).values())


@pytest.mark.parametrize(
    ("new", "why"),
    [
        ("andrew-sutherland", "andrew-sutherland is in nt-agents-2026; a slug is never shared"),
        ("all", "not a slug"),
        ("zab-spare-2", "not a slug"),
        ("Olga", "not a slug"),
        ("p-12345678", "is a row of this roster already"),
        ("bob", "something is named after it already"),
    ],
)
def test_rename_checks_the_new_slug(realm, ws, capsys, new, why):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.channel(77, "bob-sandbox", set(), invite_only=False)
    capsys.readouterr()
    assert run(realm, ws, "--rename", "olga-organizer", new) == 1
    err = capsys.readouterr().err
    assert err.startswith("refused: ") and why in err, err
    assert "olga-organizer" in rows(ws)


def test_rename_moves_the_slug_and_keeps_the_rest(realm, ws, capsys):
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert run(realm, ws, "--rename", "olga-organizer", "olga") == 0
    assert 'roster rename: olga-organizer ("Olga Organizer") -> olga' in capsys.readouterr().out
    olga = rows(ws)["olga"]
    assert (olga["zulip_user_id"], olga["name"]) == (str(OLGA), "Olga Organizer")
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING  # still hers


def test_a_channel_the_provisioner_cant_read_refuses(realm, ws, capsys):
    realm.streams[CHANNEL]["subscribers"].discard(PROVISIONER)
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
    err = capsys.readouterr().err
    assert "refused: cannot read channel 55's subscribers" in err
    assert "subscribe zab-provisioner to it" in err and not ws["roster"].exists()


def test_a_public_channel_is_warned_about_at_every_sync(realm, ws, capsys):
    """Review of #638 (4): a channel made public after `!new-workshop` adopted it."""
    realm.streams[CHANNEL]["invite_only"] = False
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out
    assert "WARNING: #Harvard Halloween is public: anyone in the organization can join it" in out


def test_two_members_matching_one_legacy_row_refuse(realm, ws, capsys):
    write(ws, "slug,email\ndrew,drew@example.edu\n")
    realm.users[OLGA]["email"] = "drew@example.edu"  # never in one Zulip org: refused
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
    assert "drew: two subscribers match it" in capsys.readouterr().err


# ------------------------------------------------------- a VM in another workshop (#1534)

OTHER = "slug,email,zulip_user_id,host,ip,instance,excluded,keep_until\n"
INSTANCE = "i-0123456789abcdef0"
#: Olga's line when her row in fall-2026 has a VM until the end of May
OLGA_OUT = (
    'o olga-organizer  (Zulip user 103)  "Olga Organizer": has a VM in fall-2026, kept until '
    "2027-05-31: no row here; !roster add olga-organizer gives them one"
)
#: Olga's line when the sync gives her a row, as before #1534
OLGA_ADDED = (
    '+ olga-organizer-2  (Zulip user 103)  "Olga Organizer"  "olga@example.org"  '
    "(olga-organizer is taken)"
)


def other(ws: dict, name: str, rows: str) -> pathlib.Path:
    """Another workshop's roster on the server, passed after the kept fleet's, as the bot passes
    each one that exists (`actions._roster_sync`)."""
    path = ws["roster"].parent / f"{name}.csv"
    path.write_text(OTHER + rows)
    ws["more"] += ["--workshop-roster", f"{name}={path}"]
    return path


@pytest.mark.parametrize(
    ("cells", "line"),
    [
        (f"103,,,{INSTANCE},,2027-05-31", OLGA_OUT),
        ("103,,198.51.100.7,,,", OLGA_OUT.replace(", kept until 2027-05-31", "")),
        # #1549: her ID as `recorded_id` reads it, white space around it (the reader strips it)
        # and a leading zero: hers, where a sign, a letter or inner space is nobody's (below)
        (f" 0103 ,,,{INSTANCE},,2027-05-31", OLGA_OUT),
    ],
)
def test_a_subscriber_with_a_vm_in_another_workshop_gets_no_row(realm, ws, capsys, cells, line):
    """#1534, rule A: Olga's Zulip ID is on a row of fall-2026 that records a VM, an `instance` or
    an `ip`: an `o` line names that row, its `kept until` only when its `keep_until` is a date,
    and the seventh count; no row is written for her. Drew's `andrew-sutherland` in the kept
    fleet has another ID (7): his row takes its suffix, as before."""
    other(ws, "fall-2026", f"olga-organizer,o@example.org,{cells}\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == (
        "roster sync: 1 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, 0 unchanged, "
        "1 with a VM elsewhere"
    )
    assert out[2].startswith("+ andrew-sutherland-2  (Zulip user 1234567)  ")
    assert out[3] == line and out[4].startswith("next, for the new rows: ")
    assert list(rows(ws)) == ["andrew-sutherland-2"]


@pytest.mark.parametrize(
    "cells",
    [
        "103,ws-olga-organizer,,,,",  # torn down, or retired: its `host` kept
        "103,,,,,",  # provisioned, or never launched
        f"103,,,{INSTANCE},yes,",  # excluded there
        f",,198.51.100.7,{INSTANCE},,",  # no ID (white space alone is none too)
        f"999,,198.51.100.7,{INSTANCE},,",  # another person's (`0` is an ID nobody has)
        # #1549: no ID, but a hand edit: a sign (which `int` would read as hers), a letter, inner
        # space, more than 18 digits. Nobody's: the sync is never refused for such a cell (#1566),
        # though another roster that doesn't read (`read_roster` refuses it) stops it, exit 2
        f"+103,,,{INSTANCE},,",
        "retired",
    ],
)
def test_a_slug_taken_any_other_way_takes_its_suffix_as_before(realm, ws, capsys, cells):
    """#1534, criterion 3 and rule A: a row of Olga's elsewhere with no VM, or excluded there, a
    row without her ID or with a cell that is no ID, another person's, and a retired slug leave
    her a row here, with the next free suffix and its bracket, as before."""
    if cells == "retired":
        (ws["out"].parent / "retired.txt").write_text("olga-organizer\n")
        ws["more"] += ["--retired", str(ws["out"].parent / "retired.txt")]
    else:
        other(ws, "fall-2026", f"olga-organizer,o@example.org,{cells}\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].endswith(", 0 unchanged, 0 with a VM elsewhere") and out[2] == OLGA_ADDED


def test_vms_in_two_workshops_give_one_line_naming_the_first(realm, ws, capsys):
    """Codex round 2 on #1546 too: once fall-2026's VM ends, spring-2027's leaves her out."""
    fall = other(ws, "fall-2026", f"olga-organizer,o@example.org,103,,,{INSTANCE},,2027-05-31\n")
    other(ws, "spring-2027", "olga-o,o@example.org,103,,198.51.100.8,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out.splitlines()
    assert out[1].endswith(", 0 unchanged, 1 with a VM elsewhere") and out[2:] == [
        OLGA_OUT, rs.NOTHING_LEFT_OUT,
    ]  # fmt: skip
    fall.write_text(f"{OTHER}olga-organizer,o@example.org,103,ws-olga-organizer,,,,\n")
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert capsys.readouterr().out.splitlines()[2].startswith("o olga-o  (Zulip user 103)  ")


def test_people_left_out_alone_are_nothing_to_change_until_their_vm_ends(realm, ws, capsys):
    """#1534, criteria 1 and 4: once Søren has his row, Olga left out is nothing to change, in
    the words that say so, at every dry run alike; with nobody left out, the line of before.
    Her VM in fall-2026 ended (`host` kept), the next sync gives her a row."""
    fall = other(ws, "fall-2026", f"olga-organizer,o@example.org,103,,,{INSTANCE},,2027-05-31\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, SOREN, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert list(rows(ws)) == ["soren-kierkegaard-ostergard"]
    capsys.readouterr()
    said = []
    for _ in range(2):
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
        said.append(capsys.readouterr().out)
    assert said[0] == said[1] and said[0].splitlines()[1:] == [
        "roster sync: 0 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, 1 unchanged, "
        "1 with a VM elsewhere",
        OLGA_OUT,
        "nothing to change: every subscriber has a row here or a VM in another workshop, and "
        "every row is theirs",
    ]  # fmt: skip
    realm.streams[CHANNEL]["subscribers"].discard(OLGA)
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert capsys.readouterr().out.splitlines()[2:] == [rs.NOTHING_LINE]
    realm.streams[CHANNEL]["subscribers"].add(OLGA)
    fall.write_text(OTHER + "olga-organizer,o@example.org,103,ws-olga-organizer,,,,2027-05-31\n")
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert OLGA_ADDED in capsys.readouterr().out.splitlines()
    assert list(rows(ws)) == ["soren-kierkegaard-ostergard", "olga-organizer-2"]


def test_a_vm_that_ends_after_the_plan_refuses_the_apply(realm, ws, capsys):
    """#1534: the `o` lines are among the changes the apply compares (`--changes`): Olga's VM
    in fall-2026 ended after the dry run, so the apply would add her, unapproved: refused."""
    fall = other(ws, "fall-2026", f"olga-organizer,o@example.org,103,,,{INSTANCE},,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, SOREN, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    fall.write_text(OTHER + "olga-organizer,o@example.org,103,ws-olga-organizer,,,,\n")
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 1
    assert capsys.readouterr().err == f"refused: {rs.CHANGED}; nothing written\n"
    assert not ws["roster"].exists()


def test_a_vm_that_begins_after_the_plan_adds_nobody_unapproved(realm, ws, capsys):
    """Codex round 1 on #1546: Olga's VM in fall-2026 begins after a plan that adds her. Beside
    Søren's addition, the apply is refused (`CHANGED`); alone, the apply finds nothing to
    change, and writes nothing, exit 0, as when the one subscriber a plan adds has left by
    then (#708)."""
    fall = other(ws, "fall-2026", "")
    for members, code in (({SOREN, OLGA}, 1), ({OLGA}, 0)):
        fall.write_text(OTHER)
        realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, *members}
        assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
        assert "+ olga-organizer  (Zulip user 103)" in capsys.readouterr().out
        fall.write_text(f"{OTHER}olga-o,o@example.org,103,,,{INSTANCE},,\n")
        assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == code
        out, err = capsys.readouterr()
        assert err == (f"refused: {rs.CHANGED}; nothing written\n" if code else "")
        assert code or out.endswith(f"{rs.NOTHING_LEFT_OUT}\n")
        assert not ws["roster"].exists()


#: `!roster add olga-organizer`'s plan (#1534): the sync's `+` line, and what stays hers, then
#: the sync's `next` line
OLGA_ADD = [
    f"roster add: {OLGA_ADDED}; their VM in fall-2026 (olga-organizer) stays theirs",
    "next, for the new rows: !launch, then !provision zulip, !provision repos and !rollout "
    "(ORGANIZERS §3: with `all` on launch day), or !adopt-spare <slug> zab-spare-N for a late "
    "joiner",
]


def append_row(ws: dict, **cells: str) -> None:
    """A row added to the roster by hand, its other cells empty."""
    with open(ws["roster"], newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields, data = list(reader.fieldnames or ()), list(reader)
    fields += [column for column in cells if column not in fields]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows([*data, {**dict.fromkeys(fields, ""), **cells}])
    write(ws, buffer.getvalue())


def left_out(realm, ws, capsys) -> pathlib.Path:
    """Søren's row synced, and Olga left out by her row with a VM in fall-2026."""
    fall = other(ws, "fall-2026", f"olga-organizer,o@example.org,103,,,{INSTANCE},,2027-05-31\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, SOREN, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert OLGA_OUT in capsys.readouterr().out.splitlines()
    return fall


def test_add_gives_someone_left_out_the_row_a_sync_gave(realm, ws, capsys):
    """#1534, design H 6: `--add` of the slug on Olga's `o` line plans the row a sync gave her
    before, its plan's two lines exactly, and writes it; a sync after it counts her row
    `unchanged`, with no `o` line, and has nothing to change."""
    left_out(realm, ws, capsys)
    before = ws["roster"].read_text()
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr() == ("\n".join([*OLGA_ADD, "dry run: nothing written\n"]), "")
    assert ws["roster"].read_text() == before
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), recheck=False) == 0
    kept = f"{ws['roster']} (the previous one is {ws['roster']}.bak)"
    assert capsys.readouterr() == ("\n".join([*OLGA_ADD, f"written: {kept}\n"]), "")
    olga = rows(ws)["olga-organizer-2"]
    assert (olga["zulip_user_id"], olga["name"], olga["email"]) == (
        "103", "Olga Organizer", "olga@example.org",
    )  # fmt: skip
    assert list(rows(ws)) == ["soren-kierkegaard-ostergard", "olga-organizer-2"]
    aws_common.read_roster(str(ws["roster"]))
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out.splitlines()
    assert out[1].endswith(", 0 excluded, 2 unchanged, 0 with a VM elsewhere")
    assert out[2:] == [rs.NOTHING_LINE]


def test_an_added_row_removed_is_an_x_line_and_its_person_on_no_o_line(realm, ws, capsys):
    """#1549 item 3, A22's left-out path offline: once `--add` gave Olga her row and `--remove`
    excluded it, the next sync lists that row on an `x` line and has no `o` line for her, her VM
    in fall-2026 still there: a person with a row here is never left out (design §C). Nothing
    to change, in the line of before."""
    left_out(realm, ws, capsys)
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL)) == 0
    assert run(realm, ws, "--remove", "olga-organizer-2") == 0
    assert rows(ws)["olga-organizer-2"]["excluded"] == "yes"
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert capsys.readouterr().out.splitlines()[1:] == [
        "roster sync: 0 added, 0 renamed, 0 removed, 0 left the channel, 1 excluded, 1 unchanged, "
        "0 with a VM elsewhere",
        "x olga-organizer-2: excluded (!roster remove): not added again",
        rs.NOTHING_LINE,
    ]


def test_add_takes_either_slug_of_someone_with_vms_in_two_workshops(realm, ws, capsys):
    """#1534, the case table's row 12: the `o` line names fall-2026's row, and `--add` takes
    spring-2027's too, whose VM it says stays hers."""
    left_out(realm, ws, capsys)
    other(ws, "spring-2027", "olga-o,o@example.org,103,,198.51.100.8,,,\n")
    assert run(realm, ws, "--add", "olga-o", str(CHANNEL), "--dry-run") == 0
    said = capsys.readouterr().out.splitlines()[0]
    assert said == OLGA_ADD[0].replace("fall-2026 (olga-organizer)", "spring-2027 (olga-o)")


@pytest.mark.parametrize("meanwhile", ["left", "renamed"])
def test_an_add_whose_row_changed_after_the_plan_writes_nothing(realm, ws, capsys, meanwhile):
    """#1534, design H 6: Olga left the channel between the dry run and the apply, so nobody is
    left out by her row now; or her name changed, so the row isn't the approved one: refused."""
    left_out(realm, ws, capsys)
    before = ws["roster"].read_text()
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), "--dry-run") == 0
    if meanwhile == "left":
        realm.streams[CHANNEL]["subscribers"].discard(OLGA)
    else:
        realm.users[OLGA]["full_name"] = "Olga O."
    capsys.readouterr()
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), recheck=False) == 1
    assert capsys.readouterr().err.splitlines()[-1] == (
        "refused: the channel's subscribers or the rosters changed since the plan was last "
        "checked, so this is not the approved row: request !roster add olga-organizer again; "
        "nothing written"
    )
    assert ws["roster"].read_text() == before


#: `--add`'s refusals (#1534, design §C), in the order they are checked
HERE = (
    'soren-kierkegaard-ostergard is a row of this roster: !roster add takes the slug on an "o" '
    "line of !roster sync, a row in another workshop"
)
NOBODY = (
    ': !roster sync leaves nobody out for it now: !roster add takes the slug on an "o" line of '
    "!roster sync, and a sync gives every other subscriber a row itself"
)


@pytest.mark.parametrize(
    ("case", "slug", "said"),
    [
        ("here", "soren-kierkegaard-ostergard", HERE),
        ("hers here", "olga-organizer", "olga-organizer: its person has a row here already: olga"),
        ("hers here, by e-mail", "olga-organizer", "olga-organizer: its person has a row here "
         "already: olga"),
        ("hers here, excluded", "olga-organizer", "olga-organizer: its person has a row here "
         "already, olga, excluded: !roster restore olga brings it back"),
        ("no such row", "nobody", "nobody" + NOBODY),
        ("retired", "old-slug", "old-slug" + NOBODY),
        ("no ID there", "olga-organizer", "olga-organizer" + NOBODY),
        ("a cell that is no ID there", "olga-organizer", "olga-organizer" + NOBODY),  # #1549
        ("no VM there", "olga-organizer", "olga-organizer" + NOBODY),
        ("excluded there", "olga-organizer", "olga-organizer" + NOBODY),
        ("not in the channel", "olga-organizer", "olga-organizer" + NOBODY),
        ("the provisioner's", "zab-provisioner", "zab-provisioner" + NOBODY),
    ],
)  # fmt: skip
def test_add_refuses_a_slug_that_leaves_nobody_out(realm, ws, capsys, case, slug, said):
    """#1534, design H 7: a row of this roster; a person with a row here (by ID, by a legacy
    row's e-mail, excluded); and one sentence for every other case, a slug no other workshop
    has, a retired one, a row there without her ID or with a cell that is no ID, without a VM,
    excluded there, a person not in the channel and the provisioner, whose key reads it. Each
    writes nothing, exit 1."""
    fall = left_out(realm, ws, capsys)
    there = {
        "no ID there": f"olga-organizer,o@example.org,,,,{INSTANCE},,\n",
        "a cell that is no ID there": f"olga-organizer,o@example.org,+103,,,{INSTANCE},,\n",
        "no VM there": "olga-organizer,o@example.org,103,ws-olga-organizer,,,,\n",
        "excluded there": f"olga-organizer,o@example.org,103,,,{INSTANCE},yes,\n",
        "the provisioner's": f"zab-provisioner,p@example.org,150,,,{INSTANCE},,\n",
    }
    if case in there:
        fall.write_text(OTHER + there[case])
    elif case.startswith("hers here"):
        email, uid = ("olga@example.org", "") if "e-mail" in case else ("o2@example.org", "103")
        mark = "yes" if "excluded" in case else ""
        append_row(ws, slug="olga", email=email, zulip_user_id=uid, excluded=mark)
    elif case == "retired":
        (ws["out"].parent / "retired.txt").write_text("old-slug\n")
        ws["more"] += ["--retired", str(ws["out"].parent / "retired.txt")]
    elif case == "not in the channel":
        realm.streams[CHANNEL]["subscribers"].discard(OLGA)
    before = ws["roster"].read_text()
    capsys.readouterr()
    assert run(realm, ws, "--add", slug, str(CHANNEL), "--dry-run") == 1
    assert capsys.readouterr() == ("", f"refused: {said}\nnothing written\n")
    assert ws["roster"].read_text() == before


@pytest.mark.parametrize("case", ["no VM there", "excluded there", "left the channel"])
def test_add_names_the_row_here_of_someone_no_sync_would_list(realm, ws, capsys, case):
    """#1548, question 6, as built: a person with a row here is refused as one before `--add`
    asks whether a sync could leave them out by the other workshop's row. Without Olga's row
    here, each case is `NOBODY`'s (the test above). With that row, which has no VM, the refusal
    names it. Each writes nothing, exit 1."""
    fall = left_out(realm, ws, capsys)
    if case == "no VM there":
        fall.write_text(OTHER + "olga-organizer,o@example.org,103,ws-olga-organizer,,,,\n")
    elif case == "excluded there":
        fall.write_text(f"{OTHER}olga-organizer,o@example.org,103,,,{INSTANCE},yes,\n")
    else:
        realm.streams[CHANNEL]["subscribers"].discard(OLGA)
    append_row(ws, slug="olga", email="o2@example.org", zulip_user_id="103")
    before = ws["roster"].read_text()
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), "--dry-run") == 1
    assert capsys.readouterr() == (
        "",
        "refused: olga-organizer: its person has a row here already: olga\nnothing written\n",
    )
    assert ws["roster"].read_text() == before


def test_a22s_two_paths_read_the_scripts_own_lines(realm, ws, capsys):
    """#1534, A22's helpers against the real script: `vm_elsewhere` takes the left-out path
    exactly where the script leaves the person out (a VM, an `ip` or an `instance`, not
    excluded, their ID); then the sync's `o` line starts as `left_out_line`, its nothing line is
    A22's, and `added_by` reads the slug off `--add`'s plan."""
    from e2e.admin.test_scenarios_5_roster_sync import (
        NOTHING,
        NOTHING_LEFT_OUT,
        added_by,
        left_out_line,
        vm_elsewhere,
    )

    assert (NOTHING, NOTHING_LEFT_OUT) == (rs.NOTHING_LINE, rs.NOTHING_LEFT_OUT)
    e2e = other(ws, "zab-admin-e2e", "")
    for cells in ("103,,,,,", "103,ws-x,,,,", f"103,,,{INSTANCE},,", "103,,198.51.100.7,,,",
                  f"103,,,{INSTANCE},yes,", f",,,{INSTANCE},,", f"104,,,{INSTANCE},,"):  # fmt: skip
        e2e.write_text(f"{OTHER}olga-organizer,o@example.org,{cells}\n")
        with open(e2e, newline="", encoding="utf-8") as f:
            path = vm_elsewhere(csv.DictReader(f), OLGA)
        assert bool(path) == (str(OLGA) in rs.vms_elsewhere([f"zab-admin-e2e={e2e}"])), cells
    e2e.write_text(f"{OTHER}olga-organizer,o@example.org,103,,,{INSTANCE},,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, OLGA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out
    assert left_out_line("olga-organizer", OLGA) in out and out.endswith(f"{NOTHING_LEFT_OUT}\n")
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), "--dry-run") == 0
    assert added_by(capsys.readouterr().out, OLGA, "olga-organizer") == "olga-organizer-2"


# ------------------------------------------------------ an address hidden from the key (#1538)

ADA = 123
#: The bracket of a new row whose address the provisioner's key can't see (design C.1)
HIDDEN = 'their address is hidden from "zab-provisioner": Zulip\'s placeholder instead'
#: Ada's `+` line, her address hidden, her slug taken by a row of this roster
ADA_HIDDEN = (
    '+ ada-lovelace-2  (Zulip user 123)  "Ada Lovelace"  "user123@org.zulipchat.com"  '
    f"(ada-lovelace is taken; {HIDDEN})"
)
ADA_ROW = "ada-lovelace,ada@example.org,,{},,,\n"  # a CSV's row of hers, under `ROWS`: no ID
ADA_LEFT = (
    "= ada-lovelace: left the channel (not in it, or deactivated), but it has a VM "
    "(ws-ada-lovelace): left alone; its end is the organizers' (!retire)"
)


@pytest.mark.parametrize(
    ("visibility", "hides"),
    [(ADMINS, True), (NO_ONE, True), (MODERATORS, False), (MEMBERS, False), (EVERYONE, False)],
)
def test_a_new_rows_line_says_when_its_address_is_hidden_from_the_key(
    realm, ws, capsys, visibility, hides
):
    """#1538, design C.1, H 1 and 3: Ada at *Admins only* or *Nobody* hides her address from
    the provisioner, a Moderator: her `+` line has the bracket, and her row Zulip's placeholder,
    as before. At *Admins and moderators* or wider the key reads it: no bracket. A22's `added`
    reads the slug off the line either way."""
    from e2e.admin.test_scenarios_5_roster_sync import added

    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=visibility)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out
    cell = "user123@org.zulipchat.com" if hides else "ada@example.org"
    line = f'+ ada-lovelace  (Zulip user 123)  "Ada Lovelace"  "{cell}"'
    assert out.splitlines()[2] == (f"{line}  ({HIDDEN})" if hides else line)
    assert added(out, ADA) == "ada-lovelace"
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert rows(ws)["ada-lovelace"]["email"] == cell


def test_a_hidden_address_beside_a_suffix_gives_both_notes_in_that_order(realm, ws, capsys):
    """#1538, design C.1 and H 2: the slug's note first, then the address's."""
    (ws["out"].parent / "retired.txt").write_text("ada-lovelace\n")
    ws["more"] += ["--retired", str(ws["out"].parent / "retired.txt")]
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=NO_ONE)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[2] == ADA_HIDDEN


def test_a_refused_address_keeps_its_note_and_a_hidden_one_takes_hiddens(realm, ws, capsys):
    """#1538, design C.1 and H 3: Mary's address, which the key reads and the scripts refuse,
    keeps `PLACEHOLDER`, as in the test of #641 above; Niamh's, refused too but hidden from the
    key, takes `HIDDEN` alone."""
    realm.human(401, "Mary O'Brien", "mary.o'brien@uni.example.edu")  # moderators may read it
    realm.human(403, "Niamh O'Hara", "niamh.o'hara@uni.example.ie", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, 401, 403}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[2:4] == [
        '+ mary-o-brien  (Zulip user 401)  "Mary O\'Brien"  "user401@org.zulipchat.com"  (their '
        "address is not one the scripts take: a placeholder address instead)",
        '+ niamh-o-hara  (Zulip user 403)  "Niamh O\'Hara"  "user403@org.zulipchat.com"  '
        f"({HIDDEN})",
    ]


def test_only_a_null_or_empty_delivery_email_is_hidden():
    """#1538, design C.1 and H 4: `hidden` is `move_bots.hidden`'s test, a `delivery_email`
    that is there, null or empty. A user object without the field (a server before feature
    level 163) gets no bracket, or the refused address's. A later sync takes an address from
    that field alone (`seen_address`, #1629): `email` may be a placeholder."""
    import move_bots

    reader = '"zab-provisioner"'
    ada = {"user_id": ADA, "full_name": "Ada Lovelace", "email": "user123@org.zulipchat.com"}
    for user, note in (
        (ada, ""),
        ({**ada, "delivery_email": None}, HIDDEN),
        ({**ada, "delivery_email": ""}, HIDDEN),
        ({**ada, "delivery_email": "ada@example.org"}, ""),
        ({**ada, "email": "o'hara@example.org"}, rs.PLACEHOLDER),
    ):
        assert rs.row_address(user, "org.zulipchat.com", reader)[1] == note, user
        assert rs.hidden(user) == move_bots.hidden(dict(user)) == (note == HIDDEN), user
        assert rs.seen_address(user) == (user.get("delivery_email") or ""), user


SAME = "roster sync: 0 added, 0 renamed, 0 removed, 0 left the channel, 0 excluded, {} unchanged, "


@pytest.mark.parametrize("how", ["hidden", "refused", "case"])
def test_an_address_the_sync_cant_take_never_replaces_the_cell(realm, ws, capsys, how):
    """#1629, the case table: Drew hides his address after his row took it, changes it to one
    the scripts refuse, or changes only its case. His row keeps the last address the key saw,
    `unchanged`, and the sync has nothing to change."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    before = ws["roster"].read_text()
    drew = realm.users[DREW]
    if how == "hidden":
        drew |= {"visibility": NO_ONE, "email": "drew@new.example.org"}
    elif how == "refused":
        drew["email"] = "d'rew@example.edu"
    else:
        drew["email"] = "Drew@Example.edu"
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert capsys.readouterr().out.splitlines()[1:] == [
        SAME.format(4) + "0 with a VM elsewhere", rs.NOTHING_LINE,
    ]  # fmt: skip
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert ws["roster"].read_text() == before


def test_a_placeholder_is_replaced_once_the_key_sees_the_address(realm, ws, capsys):
    """#1629: 李明 lets moderators see her address after her row took Zulip's placeholder. The
    next sync writes it; hidden again, the row keeps it. An address that changes between the
    plan and the apply is not the approved one: the apply writes nothing."""
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.users[LI]["visibility"] = MODERATORS
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        SAME.format(3) + "0 with a VM elsewhere, 1 with a new e-mail",
        '~ p-12345678: e-mail "user12345678@org.zulipchat.com" -> "li@example.cn"',
        "dry run: nothing written",
    ]
    realm.users[LI]["email"] = "li@new.example.cn"
    before = ws["roster"].read_text()
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 1
    assert capsys.readouterr().err == f"refused: {rs.CHANGED}; nothing written\n"
    assert ws["roster"].read_text() == before
    realm.users[LI]["email"] = "li@example.cn"
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 0
    assert rows(ws)["p-12345678"]["email"] == "li@example.cn"
    realm.users[LI]["visibility"] = ADMINS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING


@pytest.mark.parametrize(
    ("cells", "line"),
    [
        (",,,,", None),  # `old` holds nothing: removed by the same sync, its address free
        ("ws-old,198.51.100.4,,,", "= old: left the channel (not in it, or deactivated), but it "
         "has a VM (ws-old): left alone; its end is the organizers' (!retire)"),
        (",,,,yes", "x old: excluded (!roster remove): not added again"),
    ],
)  # fmt: skip
def test_a_new_address_that_another_row_has_changes_neither(realm, ws, capsys, cells, line):
    """#1629 criterion 4: Drew's new address is on the row `old`, whose person left or was
    excluded. Neither row's e-mail changes, an `=` line says so, and the rest of the sync goes
    on: alone it is nothing to change, and Olga's new row is still planned."""
    write(ws, ROWS + "drew,drew@example.edu,1234567,,,,,\n" + f"old,NEW@example.edu,999,{cells}\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    realm.users[DREW] |= {"email": "new@example.edu"}
    kept = (
        '= drew: e-mail "drew@example.edu" kept: Zulip has "new@example.edu", which old\'s row '
        "would share: neither row's e-mail changes"
    )
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0  # Drew's name too: a change
    out = capsys.readouterr().out
    if line is None:
        assert kept not in out and "- old: not in the channel" in out
        assert {k: r["email"] for k, r in rows(ws).items()} == {"drew": "new@example.edu"}
        return
    assert kept in out.splitlines() and "with a new e-mail" not in out
    emails = {"drew": "drew@example.edu", "old": "NEW@example.edu"}
    assert {k: r["email"] for k, r in rows(ws).items()} == emails
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out.splitlines()
    assert out[2:] == [kept, line, rs.NOTHING_LINE] and ", 1 unchanged, " in out[1]
    realm.streams[CHANNEL]["subscribers"].add(OLGA)
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    emails["olga-organizer"] = "olga@example.org"
    assert {k: r["email"] for k, r in rows(ws).items()} == emails


def test_the_roster_as_written_decides_whether_two_rows_share_an_address(realm, ws, capsys):
    """#1629: Drew and Olga swap their addresses, and someone new has the one Søren gave up:
    each row follows Zulip, where the last refused the whole sync before. Once Søren hides his,
    the new row's address is still on his: refused, as before."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, OLGA, SOREN}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.users[DREW]["email"], realm.users[OLGA]["email"] = "olga@example.org", "drew@example.edu"
    realm.users[SOREN]["email"] = "soren@new.example.dk"
    realm.human(ADA, "Ada Lovelace", "soren@example.dk")
    realm.streams[CHANNEL]["subscribers"].add(ADA)
    realm.users[SOREN]["visibility"] = NO_ONE
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 1
    assert "refused: duplicate email 'soren@example.dk'" in capsys.readouterr().err
    realm.users[SOREN]["visibility"] = MODERATORS
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    assert "0 unchanged, 0 with a VM elsewhere, 3 with a new e-mail\n" in capsys.readouterr().out
    assert {int(r["zulip_user_id"]): r["email"] for r in rows(ws).values()} == {
        who: realm.users[who]["email"] for who in (DREW, OLGA, SOREN, ADA)
    }


def test_a_row_that_keeps_its_address_stops_the_next_rows_too():
    """#1629: `a` can't take `b`'s address, so `c` can't take the one `a` keeps; `d` can."""
    people = [{"slug": s, "email": f"{s}@x.org"} for s in "abcd"]
    wanted = {"a": "B@x.org", "c": "a@x.org", "d": "new@x.org"}
    assert rs.settle_addresses(people, wanted) == {"a": "b", "c": "a"}
    assert wanted == {"d": "new@x.org"}


def test_an_excluded_rows_e_mail_is_not_refreshed(realm, ws, capsys):
    """#1629's case table: an excluded row is listed, never refreshed. A row with an ID and no
    e-mail (a hand edit) takes the address the key sees."""
    write(ws, ROWS + "drew,drew@example.edu,1234567,,,,,yes\nolga,,103,,,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, OLGA}
    realm.users[DREW]["email"] = "drew@new.example.org"
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    out = capsys.readouterr().out
    assert '~ olga: e-mail "" -> "olga@example.org"' in out and "drew: e-mail" not in out
    emails = {"drew": "drew@example.edu", "olga": "olga@example.org"}
    assert {k: r["email"] for k, r in rows(ws).items()} == emails


def test_a_row_with_a_vm_that_gave_up_an_address_is_named(realm, ws, capsys):
    """Codex round 3 on #1632: a VM or a waker entry set up before the row's ID was recorded
    may still admit whoever holds the old address (#1459), which `!provision zulip` no longer
    finds once the row has the new one. The plan names the row, only with a VM, and never for
    a placeholder, which nobody else can come to hold."""
    write(
        ws,
        ROWS + "drew,drew@example.edu,1234567,ws-drew,198.51.100.4,,,\n"
        "olga,olga@example.org,103,,,,,\n"
        "li,user12345678@org.zulipchat.com,12345678,ws-li,198.51.100.5,,,\n",
    )
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, OLGA, LI}
    realm.users[DREW]["email"] = "drew@new.example.org"
    realm.users[OLGA]["email"] = "olga@new.example.org"
    realm.users[LI]["visibility"] = MODERATORS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1].endswith(", 3 with a new e-mail")
    assert out[-2] == (
        "new e-mail, with a VM: drew. Until each row's next rollout and next !waker on, its bots "
        "and waker may still admit whoever holds its old e-mail (ORGANIZERS §3.3)"
    )
    saved = (ws["out"].parent / "P-1" / "roster-sync.txt").read_text().splitlines()
    assert saved == out[:-1]  # approved with the rest


@pytest.mark.parametrize(
    ("holder", "said"),
    [
        ({}, True),
        ({"email": "Drew@Example.edu", "visibility": EVERYONE}, True),  # any case
        ({"email": "olga@example.org"}, False),  # nobody has it
        ({"is_active": False}, False),
        ({"is_bot": True}, False),
        ({"visibility": ADMINS}, False),  # the key can't see it
    ],
)
def test_an_old_address_another_user_has_now_is_said(realm, ws, capsys, holder, said):
    """#1587 (N1 of #1632's review): Drew gave up his address, and Olga, who is not in the
    channel, may have it now. A second line names his row when an active human whose address
    the key sees has it, whom the bridge would admit by it (`zab.config.allowed_users`). It
    names nobody: neither her ID nor her name is in the plan."""
    write(ws, ROWS + "drew,drew@example.edu,1234567,ws-drew,198.51.100.4,,,\n")
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    realm.users[DREW]["email"] = "drew@new.example.org"
    realm.users[OLGA] |= {"email": "drew@example.edu"} | holder
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    line = (
        "old e-mail held now by another Zulip user: drew. Ask each row's participant whether "
        "that account is theirs (ORGANIZERS §3.3)"
    )
    assert out[-3 if said else -2] == rs.GAVE_UP.format("drew")
    assert (line in out) is said and (out[-2] == line) is said
    assert not [x for x in out if str(OLGA) in x or "Olga" in x]


def test_an_old_address_a_new_subscriber_has_is_said_before_the_next_line(realm, ws, capsys):
    """#1587: Søren takes Drew's old address in this very sync, and Olga, a new subscriber whom
    the bulk listing leaves out (#1093), has Søren's: the line names both rows, before the
    plan's `next, …` line for her new row."""
    write(
        ws,
        ROWS + "drew,drew@example.edu,1234567,ws-drew,198.51.100.4,,,\n"
        "soren,soren@example.dk,300,ws-soren,198.51.100.5,,,\n",
    )
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW, SOREN, OLGA}
    realm.users[DREW]["email"] = "drew@new.example.org"
    realm.users[SOREN]["email"] = "drew@example.edu"
    realm.users[OLGA]["email"] = "soren@example.dk"
    realm.unlisted.add(OLGA)
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-4:-1] == [line.format("drew, soren") for line in (rs.GAVE_UP, rs.HELD, rs.NEXT)]


def test_provision_zulips_refusal_ends_once_the_row_follows_zulip(realm, ws):
    """#1629 criterion 5: Drew gave up his address and Olga took it. `!provision zulip` refuses
    his row, `binding changed`, until a sync has written his present one, which it can't while
    he hides it."""
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, DREW}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    realm.users[OLGA]["email"] = "drew@example.edu"
    realm.users[DREW] |= {"email": "drew@new.example.org", "visibility": NO_ONE}
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())

    def report() -> zp.Report:
        assert run(realm, ws, "--sync", str(CHANNEL)) == 0
        return zp.match_rows([*rows(ws).values()], admin.users(), None, no_rebind=True)[0]

    refused = report()
    assert refused.blocked and refused.holder == OLGA
    assert refused.notes[0].startswith("binding changed: refused")
    realm.users[DREW]["visibility"] = MODERATORS
    bound = report()
    assert (bound.user_id, bound.matched, bound.blocked) == (DREW, "e-mail", False)


@pytest.mark.parametrize(
    ("vm", "counts", "line"),
    [
        (",", "1 removed, 0 left", "- ada-lovelace: not in the channel, and nothing is provisioned"
         " for it: removed"),
        ("ws-ada-lovelace,198.51.100.4", "0 removed, 1 left", ADA_LEFT),
    ],
)  # fmt: skip
def test_a_hidden_new_row_beside_a_row_no_subscriber_matched_has_the_bracket_alone(
    realm, ws, capsys, vm, counts, line
):
    """#1538, design B row 9, and the decision on #1553 (comment 7805995390, the design's F2 at
    its option 2): a row from a CSV, `ada-lovelace`, with her address and no Zulip ID, and Ada,
    who hides her address. No subscriber matches the row by its e-mail, so it is `-` (it holds
    nothing) or `=` (it has a VM), and Ada gets a row of her own, its `+` line with the bracket.
    No `WARNING:` line says that the two may be one person; the counts, the exit status, the
    changes the apply compares and the rows written are as the other lines make them."""
    write(ws, ROWS + ADA_ROW.format(vm))
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [
        f"roster sync: 1 added, 0 renamed, {counts} the channel, 0 excluded, 0 unchanged, "
        "0 with a VM elsewhere",
        ADA_HIDDEN, line, rs.NEXT, "dry run: nothing written",
    ]  # fmt: skip
    assert not [x for x in out if x.startswith("WARNING: no subscriber's address")]
    changes = (ws["out"].parent / "P-1" / "roster-sync.txt").read_text().splitlines()
    assert changes == out[:-1]
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 0
    assert rows(ws)["ada-lovelace-2"]["email"] == "user123@org.zulipchat.com"
    assert ("ada-lovelace" in rows(ws)) == line.startswith("= ")


def test_once_the_person_widens_the_csvs_row_is_theirs(realm, ws, capsys):
    """#1538, design B row 10 and H 7: Ada's `+` line has the bracket beside the CSV's row
    `ada-lovelace`, and the plan is not approved. She lets moderators see her address: the next
    sync matches the CSV's row by its e-mail, the address the key now reads, a `~` line (the
    row's `name` was empty), and adds no row."""
    write(ws, ROWS + ADA_ROW.format(","))
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert ADA_HIDDEN in capsys.readouterr().out.splitlines()
    realm.users[ADA]["visibility"] = MODERATORS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[1:] == [
        "roster sync: 0 added, 1 renamed, 0 removed, 0 left the channel, 0 excluded, 0 unchanged, "
        "0 with a VM elsewhere",
        '~ ada-lovelace: name "" -> "Ada Lovelace"',
        "dry run: nothing written",
    ]


def test_an_excluded_csv_row_of_a_hidden_person_is_on_an_x_line(realm, ws, capsys):
    """#1538, ORGANIZERS §3.1: a CSV's row of Ada's, with her address and no Zulip ID,
    that the organizers excluded (`!roster remove`), is on an `x` line beside her `+`
    line, with the bracket, while she hides her address. Once she lets moderators see
    it, the sync matches that row by its e-mail and adds none."""
    write(ws, ROWS + "ada-lovelace,ada@example.org,,,,,,yes\n")
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    excluded = "x ada-lovelace: excluded (!roster remove): not added again"
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[1:4] == [
        "roster sync: 1 added, 0 renamed, 0 removed, 0 left the channel, 1 excluded, "
        "0 unchanged, 0 with a VM elsewhere",
        ADA_HIDDEN,
        excluded,
    ]
    realm.users[ADA]["visibility"] = MODERATORS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    assert capsys.readouterr().out.splitlines()[1:] == [
        "roster sync: 0 added, 0 renamed, 0 removed, 0 left the channel, 1 excluded, "
        "0 unchanged, 0 with a VM elsewhere",
        excluded,
        rs.NOTHING_LINE,
    ]


def test_a_setting_changed_after_the_plan_is_a_change_the_apply_finds(realm, ws, capsys):
    """#1538, design C.6, and Codex rounds 1 and 2 on #1553: the bracket is compared at the
    apply as every other line is. Ada lets moderators see her address after the plan: her `+`
    line, and the address on it, are not the approved ones, so the apply is refused. From
    *Admins only* to *Nobody*, a change the key can't see, the listing is the approved one, and
    so is the row written. Beside a CSV's row of hers with her name and a VM, her widening
    leaves nothing to change: the apply writes nothing, exit 0, as when the one subscriber a
    plan adds has left (#708)."""
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    realm.users[ADA]["visibility"] = MODERATORS
    capsys.readouterr()
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 1
    assert capsys.readouterr().err == f"refused: {rs.CHANGED}; nothing written\n"
    assert not ws["roster"].exists()
    realm.users[ADA]["visibility"] = ADMINS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    realm.users[ADA]["visibility"] = NO_ONE
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 0
    assert rows(ws)["ada-lovelace"]["email"] == "user123@org.zulipchat.com"
    write(
        ws,
        "slug,name,email,host,ip\nada-lovelace,Ada Lovelace,ada@example.org,ws-ada,198.51.100.4\n",
    )
    before = ws["roster"].read_text()
    realm.users[ADA]["visibility"] = ADMINS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == 0
    assert ADA_HIDDEN in capsys.readouterr().out.splitlines()
    realm.users[ADA]["visibility"] = MODERATORS
    assert run(realm, ws, "--sync", str(CHANNEL), recheck=False) == 0
    assert capsys.readouterr().out.endswith(f"{rs.NOTHING_LINE}\n")
    assert ws["roster"].read_text() == before


def test_a_hidden_row_adds_no_count_and_leaves_both_nothing_lines(realm, ws, capsys):
    """#1538, design C.3, C.4 and H 8: once Ada's row is written beside the CSV's row with a VM,
    a sync has nothing to change. Its seven counts and its nothing line are as before, without
    the bracket: the same with Olga left out by a VM elsewhere."""
    write(ws, ROWS + ADA_ROW.format("ws-ada-lovelace,198.51.100.4"))
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=ADMINS)
    realm.streams[CHANNEL]["subscribers"] = {PROVISIONER, ADA}
    assert run(realm, ws, "--sync", str(CHANNEL)) == 0
    capsys.readouterr()
    summary = (
        "roster sync: 0 added, 0 renamed, 0 removed, 1 left the channel, 0 excluded, 1 unchanged, "
        "{} with a VM elsewhere"
    )
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [summary.format(0), ADA_LEFT, rs.NOTHING_LINE]
    other(ws, "fall-2026", f"olga-organizer,o@example.org,103,,,{INSTANCE},,2027-05-31\n")
    realm.streams[CHANNEL]["subscribers"].add(OLGA)
    realm.users[OLGA]["visibility"] = ADMINS
    assert run(realm, ws, "--sync", str(CHANNEL), "--dry-run") == rs.NOTHING
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [summary.format(1), OLGA_OUT, ADA_LEFT, rs.NOTHING_LEFT_OUT]


def test_a_hidden_persons_roster_add_line_has_the_bracket(realm, ws, capsys):
    """#1538, design C.1 and H 8: `!roster add`'s plan takes the sync's `+` line, bracket
    included, and A22's `added_by` still reads its slug."""
    from e2e.admin.test_scenarios_5_roster_sync import added_by

    left_out(realm, ws, capsys)
    realm.users[OLGA]["visibility"] = ADMINS
    assert run(realm, ws, "--add", "olga-organizer", str(CHANNEL), "--dry-run") == 0
    out = capsys.readouterr().out
    line = OLGA_ADDED.replace("olga@example.org", "user103@org.zulipchat.com")
    line = line.replace("(olga-organizer is taken)", f"(olga-organizer is taken; {HIDDEN})")
    assert out.splitlines()[0] == OLGA_ADD[0].replace(OLGA_ADDED, line)
    planned = out.replace("fall-2026", "zab-admin-e2e")  # A22's workshop, as `added_by` reads it
    assert added_by(planned, OLGA, "olga-organizer") == "olga-organizer-2"


PLACED = "user123@org.zulipchat.com"  # Zulip's placeholder for Ada


@pytest.mark.parametrize(
    ("case", "email", "uid", "visibility", "matched"),
    [
        ("1", "ada@example.org", "123", MODERATORS, "e-mail"),
        ("4", PLACED, "123", ADMINS, "e-mail"),  # the placeholder is the `email` the key sees
        ("5", "some-bot@org.zulipchat.com", "", MODERATORS, ""),  # a bot's address: humans only
        ("7", "ada@example.org", "123", NO_ONE, zp.ZULIP_ID),
        ("8", PLACED, "123", MODERATORS, zp.ZULIP_ID),
        ("9", "ada@example.org", "", ADMINS, ""),  # the CSV's row: an invitation asked for
        ("10", "ada@example.org", "", MODERATORS, "e-mail"),
    ],
)
def test_provision_zulip_binds_the_case_tables_rows_as_before(
    realm, case, email, uid, visibility, matched
):
    """#1538, design B's `!provision zulip` column, unchanged (D): with `--no-rebind`, a synced
    row by its e-mail while the key sees that address on Ada's user, the placeholder included,
    else by its ID; a row from a CSV only by its e-mail, else `not on Zulip`. Row 6, a
    deactivated user's, is `test_an_id_of_a_bot_or_a_deactivated_user_is_never_linked`'s."""
    realm.human(ADA, "Ada Lovelace", "ada@example.org", visibility=visibility)
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())
    row = {"slug": "ada-lovelace", "email": email, "zulip_user_id": uid}
    (report,) = zp.match_rows([row], admin.users(), None, no_rebind=True)
    zp.invite_state(row, report)
    assert report.matched == matched, case
    if matched:
        assert (report.user_id, report.invite, report.blocked) == (ADA, "joined", False), case
        return
    assert (report.user_id, report.invite) == (None, zp.NOT_ON_ZULIP), case
    assert zp.invite_line(report) == (
        f"ada-lovelace: not on Zulip: invite {email} in Zulip (Invite users, with the "
        "participants' channel ticked), then provision again once they have joined"
    )


# ---------------------------------------------------------------- downstream of such a row

PLACEHOLDER_ROW = {
    "slug": "p-12345678", "name": "李明", "email": "user12345678@org.zulipchat.com",
    "zulip_user_id": "12345678", "first_name": "", "last_name": "",
}  # fmt: skip


def test_git_takes_the_rows_name_then_first_and_last_then_the_slug():
    assert aws_common.git_identity(PLACEHOLDER_ROW) == ("李明", "user12345678@org.zulipchat.com")
    legacy = {"slug": "ada", "first_name": "Ada", "last_name": "L", "email": "a@example.org"}
    assert aws_common.git_identity(legacy) == ("Ada L", "a@example.org")
    assert aws_common.git_identity({**legacy, "name": "Ada Lovelace"})[0] == "Ada Lovelace"
    assert aws_common.git_identity({"slug": "ada", "email": "a@example.org"})[0] == "ada"


def test_the_allow_lists_take_the_id_of_a_row_with_a_placeholder_email():
    """The ID alone, the placeholder left out as any address of a bound row is (#1459)."""
    data = tomllib.loads(push_config.render_config_toml(PLACEHOLDER_ROW))
    assert all(b["allow_user_ids"] == [LI] and "allow_emails" not in b for b in data["bots"])
    assert push_waker.allowlist(PLACEHOLDER_ROW, "p-12345678") == ([LI], [])


def test_provisioning_binds_such_a_row_by_its_id(realm):
    """`!provision zulip` (`--no-rebind`): the row's placeholder is no longer what the key
    sees once Li widens the address's visibility; the row stays Li's, by its ID."""
    realm.users[LI]["visibility"] = 5  # moderators: the provisioner reads the real address now
    admin = zp.ZulipAdmin(SITE, "prov@example.org", KEY, transport=realm.transport())
    users = admin.users()
    row = dict(PLACEHOLDER_ROW)
    (report,) = zp.match_rows([row], users, None, no_rebind=True)
    assert (report.user_id, report.matched, report.blocked) == (LI, zp.ZULIP_ID, False)
    assert row["zulip_user_id"] == "12345678"
    other = {"slug": "x", "email": "li@example.cn", "zulip_user_id": ""}  # Li's real address
    _, second = zp.match_rows([dict(PLACEHOLDER_ROW), other], users, None, no_rebind=True)
    assert second.blocked and "is still recorded for p-12345678" in second.notes[0]


def test_the_scripts_nothing_and_reserved_slugs_are_the_bots():
    """Exit 3 refuses the plan (`actions.NOTHING`, `Verb.nothing`), and the slugs it makes are
    ones the bot's grammar takes."""
    from zab.admin.actions import NOTHING
    from zab.admin.grammar import RESERVED

    assert rs.NOTHING == NOTHING
    assert not any(rs.usable(word) for word in RESERVED)
