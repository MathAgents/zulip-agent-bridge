"""`workshop/admin/roster_import.py` (ADMIN §3.1): the roster diff and its refusals.

Synthetic rosters only: fake names, `example.org` addresses, documentation IPs. No test reaches
Zulip, GitHub or EC2: the live checks are fakes, and `Ec2` and `github_token` refuse (`offline`).
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import pathlib
import stat
import urllib.error
from collections.abc import Iterator
from typing import ClassVar

import pytest
import roster_import as ri
import zulip_provision as zp

from .rosterlock import writes_locked
from .scope import with_scope

HEADER = (
    "slug,first_name,last_name,email,repo,github,host,ip,region,host_keys,zulip_user_id,"
    "zulip_invite,zulip_channel_id,notes,repo_status,github_invite"
)
# alice: a VM, bound to Zulip user 101, her login a collaborator
# bob: a VM, not on Zulip yet (an invitation went out), an open GitHub invitation
# carol: no VM, no login; erin: no VM, a login typed by an organizer, never provisioned
CURRENT = f"""{HEADER}
alice,Alice,Example,alice@example.org,MathAgents/alice,alice-gh,ws-alice,203.0.113.10,us-west-2,SHA256:aa,101,joined,201,,ok,collaborator
bob,Bob,Example,bob@example.org,MathAgents/bob,bob-old,ws-bob,203.0.113.11,us-west-2,SHA256:bb,,sent 2026-10-28 channel 202,202,,ok,pending
carol,Carol,Example,carol@example.org,,,,,,,,,,early leaver,,
erin,Erin,Example,erin@example.org,,erin-gh,,,,,,,,,,
"""  # noqa: E501
SAME = """slug,first_name,last_name,email,notes
alice,Alice,Example,alice@example.org,
bob,Bob,Example,bob@example.org,
carol,Carol,Example,carol@example.org,early leaver
erin,Erin,Example,erin@example.org,
"""
WITHOUT_CAROL = SAME.replace("carol,Carol,Example,carol@example.org,early leaver\n", "")
WITHOUT_ERIN = SAME.replace("erin,Erin,Example,erin@example.org,\n", "")
LOOKUPS = frozenset({"zulip", "invited", "github", "vm", "revoke", "names"})


class FakeChecks:
    def __init__(
        self,
        users=(),
        holds=None,
        *,
        invited=(),
        vms=(),
        no_repo=(),
        fail=(),
        during=None,
        bots=(),
        streams=(),
    ):
        self.bots = frozenset(b.casefold() for b in bots)  # bots' full names (#1561)
        self.streams = [{"stream_id": 900 + n, "name": s} for n, s in enumerate(streams)]
        self.users = {u.casefold() for u in users}
        self.invited = {u.casefold() for u in invited}
        self.revoked: list[str] = []
        self.vms = set(vms)  # (participant tag, region)
        self.holds = holds or {}  # (slug, login) -> "access" | "invited"
        self.no_repo = set(no_repo)  # slugs whose repository the token does not see
        self.fail = LOOKUPS if fail is True else set(fail)
        self.during = during  # called on every lookup (to edit the roster meanwhile)
        self.calls: list[tuple[str, ...]] = []

    def _lookup(self, kind, *args):
        self.calls.append((kind, *args))
        if self.during:
            self.during()
        if kind in self.fail:
            raise RuntimeError(f"{kind} lookup failed")

    def zulip_user(self, email):
        self._lookup("zulip", email)
        return email.casefold() in self.users

    def zulip_invited(self, email):
        self._lookup("invited", email)
        return email.casefold() in self.invited

    def revoke_invitations(self, email):
        self._lookup("revoke", email)
        self.revoked.append(email)
        self.invited.discard(email.casefold())
        return 1

    def vm(self, tag, region):
        self._lookup("vm", tag, region)
        return (tag, region) in self.vms

    def github_hold(self, slug, login):
        self._lookup("github", slug, login)
        if slug in self.no_repo:
            raise ri.NoRepository(f"the token sees no repository MathAgents/{slug}")
        return self.holds.get((slug, login), "")

    def names(self):
        self._lookup("names")
        return self.bots, self.streams


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """A check left to its live default must fail closed here, never reach AWS or `gh`."""

    def refuse(*args, **kwargs):
        raise RuntimeError("no live lookups in tests")

    monkeypatch.setattr(ri, "Ec2", refuse)
    monkeypatch.setattr(ri, "github_token", refuse)


@pytest.fixture
def paths(tmp_path):
    roster = tmp_path / "roster.csv"
    roster.write_text(CURRENT)
    roster.chmod(0o600)
    return roster, tmp_path / "upload.csv"


def run(paths, upload, *extra, checks=None):
    """The import of `upload`, with the bots' keys in `out/` beside the roster: `out_dir`."""
    roster, up = paths
    up.write_text(upload, encoding="utf-8")
    args = ["--roster", str(roster), "--input", str(up), "--out-dir", str(out_dir(paths)), *extra]
    return with_scope(ri.main, args, checks=FakeChecks() if checks is None else checks)


def out_dir(paths):
    """The workshop's `out/`, beside its roster, made only by a test that writes a key there."""
    return paths[0].parent / "out"


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return {r["slug"]: r for r in csv.DictReader(f)}


def edit(text, old, new):
    assert old in text
    return text.replace(old, new)


GOLDEN = """\
roster import: 1 added, 1 changed, 1 removed, 2 unchanged
warning: columns ignored, the scripts fill them: host
warning: columns ignored, not roster input: affiliation
+ dave
    first_name: "Dave"
    last_name: "Example"
    email: "dave@example.org"
~ carol
    first_name: "Carol" -> "Caroline"
    notes: "early leaver" -> ""
- erin
next, new rows: !launch dave, then !provision zulip dave, !provision repos dave and \
!rollout VERSION dave
"""


def test_diff_is_deterministic_in_upload_order(paths, capsys):
    # a spreadsheet export: byte-order mark, capitalised headers, an empty trailing line
    upload = (
        "\ufeffSlug,First_Name,Last_Name,Email,Notes,Host,Affiliation\n"
        "dave,Dave,Example,dave@example.org,,,Example University\n"
        "carol,Caroline,Example,carol@example.org,,,\n"
        "alice,Alice,Example,ALICE@example.org,,ws-elsewhere,\n"  # case only: no change
        "bob,Bob,Example,bob@example.org,,,\n"
        ",,,,,,\n"
    )
    outputs = []
    for _ in range(2):
        assert run(paths, upload, "--dry-run") == 0
        outputs.append(capsys.readouterr().out)
    assert outputs[0] == outputs[1] == GOLDEN + "dry run: nothing written\n"
    assert paths[0].read_text() == CURRENT
    assert run(paths, upload) == 0
    assert capsys.readouterr().out.startswith(GOLDEN + "written: ")
    assert list(rows(paths[0])) == ["dave", "carol", "alice", "bob"]


def test_unchanged_upload_writes_nothing(paths, capsys):
    """#708: its dry run exits 3, the admin bot's `NOTHING`, so the bot offers no plan; the
    apply, which writes nothing either, exits 0 as before."""
    from zab.admin.actions import NOTHING

    assert run(paths, SAME, "--dry-run") == ri.NOTHING == NOTHING
    assert capsys.readouterr().out.endswith("no changes: nothing to write\n")
    assert run(paths, SAME) == 0
    assert "no changes: nothing to write" in capsys.readouterr().out
    assert paths[0].read_text() == CURRENT
    assert not (paths[0].parent / "roster.csv.bak").exists()


def test_keeps_script_filled_columns_and_writes_atomically_with_bak(paths, capsys):
    upload = (
        "slug,first_name,last_name,email,notes,repo,github,region,host,ip,zulip_user_id,"
        "repo_status\n"
        "alice,Alice,Example,alice@example.org,moved rooms,,,,ws-x,198.51.100.1,999,failed\n"
        "bob,Bob,Example,bob@example.org,,,,,,,,\n"
        "carol,Carol,Example,carol@example.org,early leaver,,,,,,,\n"
        "erin,Erin,Example,erin@example.org,,,,,,,,\n"
    )
    # every roster column written, `instance` (#917) included, which this roster predates
    old = {slug: {**row, "instance": ""} for slug, row in rows(paths[0]).items()}
    assert run(paths, upload) == 0
    out = capsys.readouterr().out
    assert "columns ignored, the scripts fill them: host, ip, repo_status, zulip_user_id" in out
    assert '    notes: "" -> "moved rooms"' in out
    new = rows(paths[0])
    assert new["alice"] == {**old["alice"], "notes": "moved rooms"}
    assert new["bob"] == old["bob"]
    # atomic, with the previous version kept and the roster's mode preserved (personal data)
    bak = paths[0].parent / "roster.csv.bak"
    assert bak.read_text() == CURRENT
    assert stat.S_IMODE(os.stat(paths[0]).st_mode) == 0o600
    assert sorted(p.name for p in paths[0].parent.iterdir()) == [
        "roster.csv",
        "roster.csv.bak",
        "upload.csv",
    ]


def test_keep_until_is_set_by_its_column_and_kept_by_an_empty_cell_or_none(paths, capsys):
    """#570: a kept VM's end, which `!keep-until` writes too: an upload without the column, or
    with its cell empty, keeps the recorded value, as for `region`; a value sets it, in the form
    `!keep-until` takes (`t` read as `T`)."""
    with_column = SAME.replace("email,notes\n", "email,notes,keep_until\n", 1)
    with_column = with_column.replace("alice@example.org,\n", "alice@example.org,,2026-11-30\n")
    with_column = with_column.replace("bob@example.org,\n", "bob@example.org,,2026-12-01t09:30\n")
    with_column = with_column.replace("early leaver\n", "early leaver,\n")
    with_column = with_column.replace("erin@example.org,\n", "erin@example.org,,\n")
    assert run(paths, with_column) == 0
    out = capsys.readouterr().out
    assert '~ alice\n    keep_until: "" -> "2026-11-30"' in out
    assert '~ bob\n    keep_until: "" -> "2026-12-01T09:30"' in out
    after = rows(paths[0])
    assert [after[s]["keep_until"] for s in ("alice", "bob", "carol", "erin")] == [
        "2026-11-30",
        "2026-12-01T09:30",
        "",
        "",
    ]
    blank = with_column.replace(",2026-11-30\n", ",\n").replace(",2026-12-01t09:30\n", ",\n")
    for upload in (SAME, blank):  # without the column, then with every cell empty
        assert run(paths, upload, "--dry-run") == ri.NOTHING
        assert capsys.readouterr().out.endswith("no changes: nothing to write\n")
    added = with_column + "frank,Frank,Example,frank@example.org,,2027-01-31\n"
    assert run(paths, added) == 0
    assert '+ frank\n    first_name: "Frank"' in capsys.readouterr().out
    assert rows(paths[0])["frank"]["keep_until"] == "2027-01-31"


def test_a_new_row_ignores_script_columns(paths, capsys):
    """A new row carrying a removed row's `zulip_channel_id` would be handed that sandbox
    through `find_channel` (reviewer on #317)."""
    script = sorted(ri.SCRIPT_COLUMNS)
    upload = (
        f"slug,first_name,last_name,email,notes,{','.join(script)}\n"
        + "".join(line + "," * len(script) + "\n" for line in SAME.splitlines()[1:])
        + "frank,Frank,Example,frank@example.org,,"
        + ",".join(f"{c}-of-alice" for c in script)
        + "\n"
    )
    assert run(paths, upload) == 0
    out = capsys.readouterr().out
    assert '+ frank\n    first_name: "Frank"\n    last_name: "Example"\n    email: ' in out
    frank = rows(paths[0])["frank"]
    assert {c: frank.get(c, "") for c in script} == dict.fromkeys(script, "")
    assert rows(paths[0])["alice"]["zulip_channel_id"] == "201"


def test_an_upload_is_never_refused_for_the_instance_column_it_ignores(paths, capsys):
    """Codex round 9 on #1322: the import ignores an upload's `instance` (a script column), so
    two of its rows with one stale `instance`, or one that isn't an instance ID, refuse
    nothing: the roster keeps its own."""
    upload = (
        "slug,first_name,last_name,email,notes,instance\n"
        + "".join(line + ",i-0a0a0a0a\n" for line in SAME.splitlines()[1:])
        + "frank,Frank,Example,frank@example.org,,i-0a0a0a0a\n"
    )
    assert run(paths, upload) == 0, capsys.readouterr()
    assert rows(paths[0])["frank"].get("instance", "") == ""
    assert run(paths, upload.replace("i-0a0a0a0a", "not-an-id")) == 0


def test_first_import_creates_the_roster(tmp_path, capsys):
    roster, up = tmp_path / "roster.csv", tmp_path / "upload.csv"
    upload = (
        "slug,first_name,last_name,email\n"
        "zab-test-a,Ada,Example,ada@example.org\nzab-test-b,Ben,Example,ben@example.org\n"
    )
    assert run((roster, up), upload, "--dry-run") == 0
    assert not roster.exists()
    assert run((roster, up), upload) == 0
    assert "2 added, 0 changed, 0 removed, 0 unchanged" in capsys.readouterr().out
    assert stat.S_IMODE(os.stat(roster).st_mode) == 0o600
    assert roster.read_text().splitlines()[0] == ",".join(ri.ROSTER_COLUMNS)
    assert list(rows(roster)) == ["zab-test-a", "zab-test-b"]
    assert not (tmp_path / "roster.csv.bak").exists()


@pytest.mark.parametrize(
    ("upload", "code", "reason"),
    [
        (SAME + "alice,Alicia,Other,alicia@example.org,\n", 2, "duplicate slug"),
        (SAME + "frank,Frank,Example,BOB@example.org,\n", 2, "duplicate email"),
        (SAME + "zab-spare-2,Spare,Example,spare@example.org,\n", 2, "spare VM names"),
        (SAME + "Frank,Frank,Example,frank@example.org,\n", 2, "invalid slug"),
        (SAME.replace(",notes\n", ",notes,github\n").replace("leaver\n", "leaver,alice-gh\n"), 1,
         "duplicate github"),
    ],
)  # fmt: skip
def test_refuses_duplicates_and_spare_slugs(paths, capsys, upload, code, reason):
    assert run(paths, upload) == code
    assert reason in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT


# ------------------------------------------------------------------------------- removals


def test_refuses_removing_or_renaming_a_launched_row(paths, capsys):
    without_bob = edit(SAME, "bob,Bob,Example,bob@example.org,\n", "")
    assert run(paths, without_bob) == 1
    err = capsys.readouterr().err
    assert f"refused: bob: has a VM (ws-bob): {ri.STAYS}\n" in err
    assert "nothing written" in err
    renamed = edit(SAME, "alice,Alice", "alice2,Alice")
    assert run(paths, renamed) == 1
    assert "alice: has a VM (ws-alice, renamed to alice2?)" in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT
    # a row with no VM, nobody on Zulip and no invitation may be renamed (or removed: erin)
    checks = FakeChecks()
    assert run(paths, edit(SAME, "carol,Carol", "caro,Carol"), "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    assert "+ caro\n" in out and "- carol\n" in out
    assert checks.calls == [
        ("vm", "carol", "us-west-2"),
        ("zulip", "carol@example.org"),
        ("invited", "carol@example.org"),
        ("names",),  # last, for the warnings: nothing was refused (#1561)
    ]


#: A row of `TABLE`'s, under its header: `{}` is its `host`, `ip` and `instance` cells.
TABLE = "slug,first_name,last_name,email,host,ip,instance,region\n"
BOB = "bob,Bob,Example,bob@example.org,{},us-west-2\n"


#: A removal's line when a check of what holds it can't be made (fail closed)
CANNOT = "removing it: cannot check its bots' keys, VM, address and login"
#: Without a `host`, its teardown leaves nothing: the import's refusal says to tear it down
TEARDOWN = "removing or renaming it is refused; tear it down first"


@pytest.mark.parametrize(
    ("cells", "said", "then"),
    [
        # `{}`: the rename's hint, inside the brackets
        ("ws-bob,203.0.113.11,", "has a VM (ws-bob{})", ri.STAYS),  # launched, or a spare adopted
        ("ws-bob,,i-0123456789abcdef0", "has a VM (ws-bob{})", ri.STAYS),  # #917: by its instance
        # !teardown, !retire, or launch.py's `_forget_stale`, whose VM may still be there
        ("ws-bob,,", "keeps its host (ws-bob{}), with no VM in the roster", ri.STAYS),
        # an `ip` without a `host`, a hand edit: no EC2 call
        (",203.0.113.11,", "has a VM (203.0.113.11{})", TEARDOWN),
    ],
)
def test_a_row_that_has_or_had_a_vm_stays_and_says_which(paths, capsys, cells, said, then):
    """#1545: a teardown, `!retire`'s too, clears `ip` and `instance` and keeps `host`, so that
    launch.py leaves the row alone and its slug goes to nobody else (ADMIN §3.3). Leaving it out,
    renaming it and changing its region stay refused, in words that say what the roster records
    and never send the organizer to tear one down for nothing, with no live lookup. A row with
    an `ip` and no `host` keeps nothing after its teardown, which it is told to do (Codex round
    1 on #1554). An `instance` alone is EC2's to decide (`test_an_instance_alone_…`)."""
    paths[0].write_text(TABLE + BOB.format(cells))
    head = "slug,first_name,last_name,email,region\n"
    bare, hint = said.format(""), said.format(", renamed to bob2?")
    for upload, refusal in (
        (head, f"bob: {bare}: {then}"),
        (head + "bob2,Bob,Example,bob@example.org,\n", f"bob: {hint}: {then}"),
        (head + "bob,Bob,Example,bob@example.org,us-east-2\n", f"bob: {bare}: {ri.REGION_KEPT}"),
    ):
        checks = FakeChecks()
        assert run(paths, upload, "--region", "us-east-2", checks=checks) == 1
        assert f"refused: {refusal}" in capsys.readouterr().err
        assert checks.calls == []
    assert paths[0].read_text() == TABLE + BOB.format(cells)
    # never launched, a row's region and its removal are EC2's to decide, as before
    paths[0].write_text(TABLE + BOB.format(",,"))
    checks = FakeChecks()
    assert run(paths, head, "--region", "us-east-2", "--dry-run", checks=checks) == 0
    assert "- bob" in capsys.readouterr().out
    assert checks.calls[0] == ("vm", "bob", "us-west-2")


def test_an_instance_alone_is_ec2s_to_decide(paths, capsys):
    """Codex on #1554: an `instance` without a `host` or an `ip`, from a launch that failed
    before launch.py wrote the host, is EC2's to decide by its tag in its region, as on main:
    a teardown can't clear an instance EC2 no longer lists, and a refusal would last."""
    head = "slug,first_name,last_name,email,region\n"
    for vms, code in (((), 0), ({("bob", "us-west-2")}, 1)):
        paths[0].write_text(TABLE + BOB.format(",,i-0123456789abcdef0"))
        checks = FakeChecks(vms=vms)
        assert run(paths, head, "--region", "us-east-2", "--dry-run", checks=checks) == code
        said = capsys.readouterr()
        assert checks.calls[0] == ("vm", "bob", "us-west-2")
        refused = f"refused: bob: a VM tagged participant=bob is in us-west-2: {TEARDOWN}\n"
        assert (refused in said.err) if code else ("- bob" in said.out)


def test_launched_is_a_host_or_an_ip():
    """#1545: a `host`, which a teardown keeps, or an `ip`, as on main; an `instance` alone is
    EC2's to decide (Codex on #1554). `records_vm` reads the two that a teardown clears
    (`actions.Row.launched`'s test)."""
    for row, launched, now in (
        ({}, False, False),
        ({"host": "ws-bob"}, True, False),
        ({"ip": "203.0.113.11"}, True, True),
        ({"instance": "i-0123456789abcdef0"}, False, True),
        ({"host": " ", "ip": " ", "instance": " "}, False, False),
    ):
        assert (ri.launched(row), ri.records_vm(row)) == (launched, now), row
        assert bool(ri.vm_words(row)) is launched


def test_the_kept_rows_words_are_as_quoted():
    """#1545: ADMIN §3.1, ORGANIZERS §3.1 and the changelog quote them whole."""
    assert ri.STAYS == (
        "removing or renaming it is refused, after a teardown too, so that its slug goes to nobody "
        "else; keep it in the CSV, under its slug, and send !roster import again"
    )
    assert ri.REGION_KEPT == (
        "its recorded region never changes (workshop/aws/README.md); leave its region empty in the "
        "CSV, which keeps it, and send !roster import again"
    )
    assert ri.leftover("zab-test-a", "a bot named Codex · zab-test-a exists", ri.ADDED) == (
        "zab-test-a: a bot named Codex · zab-test-a exists: !provision zulip may give it to a row "
        "with the slug; if it is not theirs, reject this plan and give the row another slug"
    )  # #1561, item 2
    assert ri.ON_ZULIP == (  # #1561
        "removing or renaming it is refused, so that no new row with its slug may get its bots and "
        "sandbox; keep it in the CSV, under its slug, and send !roster import again"
    )
    assert ri.leftover("dave", "a bot named Codex · dave exists", ri.TAKEN_OUT) == (  # #1561
        "dave: a bot named Codex · dave exists: !provision zulip may give it to a row with the "
        "slug; nothing recorded for the row holds it, so the CSV takes the row out or renames it "
        "all the same"
    )
    root = pathlib.Path(__file__).resolve().parents[2]
    for doc in ("docs/ADMIN.md", "docs/ORGANIZERS.md"):
        text = " ".join((root / doc).read_text(encoding="utf-8").split())
        assert ri.ON_ZULIP in text and f"{ri.LEFTOVER}; {ri.TAKEN_OUT}" in text, doc
        assert f"{ri.LEFTOVER}; {ri.ADDED}" in text, doc


def test_refuses_removing_or_renaming_a_bound_row_without_a_vm(paths, capsys):
    """Its slug, re-added for someone else, would get `<slug>-sandbox` and its history."""
    bound = edit(CURRENT, "carol@example.org,,,,,,,,,,", "carol@example.org,,,,,,,103,joined,203,")
    paths[0].write_text(bound)
    checks = FakeChecks()
    assert run(paths, WITHOUT_CAROL, checks=checks) == 1
    err = capsys.readouterr().err
    assert (
        "refused: carol: bound to Zulip user 103: removing or renaming it is refused (a new row "
        "with its slug would inherit carol-sandbox and its history); remove it by hand after "
        "teardown"
    ) in err
    assert checks.calls == []  # the roster alone decides it
    assert run(paths, edit(SAME, "carol,Carol", "caro,Carol")) == 1
    assert "carol: bound to Zulip user 103, renamed to caro?" in capsys.readouterr().err
    assert paths[0].read_text() == bound
    assert not (paths[0].parent / "roster.csv.bak").exists()


def test_joined_without_an_id_counts_as_bound(tmp_path, capsys):
    """The reviewer's reproduction on #317: a run without `--no-rebind` cleared the id of a
    user it no longer matched, and `zulip_invite = joined` stayed. Nobody has the address in
    the listing, yet the row is the participant's."""
    current = f"""{HEADER}
alice,Alice,Ex,alice@example.org,,,,,,,,joined,201,,,
bob,Bob,Ex,bob@example.org,,,,,,,,,,,,
"""
    paths = (tmp_path / "roster.csv", tmp_path / "upload.csv")
    paths[0].write_text(current)
    checks = FakeChecks()
    upload = "slug,first_name,last_name,email\nalice,Alice,Ex,stranger@example.net\n"
    assert run(paths, upload + "bob,Bob,Ex,bob@example.org\n", checks=checks) == 1
    assert (
        "alice: e-mail change of a row recorded as joined (zulip_invite): a rebind"
        in capsys.readouterr().err
    )
    assert run(paths, "slug,first_name,last_name,email\nbob,Bob,Ex,bob@example.org\n") == 1
    assert (
        "alice: recorded as joined (zulip_invite): removing or renaming it is refused (a new row "
        "with its slug would inherit alice-sandbox"
    ) in capsys.readouterr().err
    assert checks.calls == []
    assert paths[0].read_text() == current
    # a hand-edited id is no proof of anything either way
    paths[0].write_text(current.replace(",,joined,201", ",x1,,201"))
    assert run(paths, upload + "bob,Bob,Ex,bob@example.org\n") == 1
    assert "alice: e-mail change: cannot check the old address: invalid zulip_user_id 'x1'" in (
        capsys.readouterr().err
    )


def test_refuses_removing_a_row_whose_participant_joined_unrecorded(paths, capsys):
    """Joined through the invitation before `zulip_provision.py` recorded the user: only the
    live lookup sees it (codex round 4)."""
    checks = FakeChecks(users=["Carol@example.org"])
    assert run(paths, WITHOUT_CAROL, checks=checks) == 1
    assert (
        "refused: carol: a Zulip user has its address: removing or renaming it is refused (a new "
        "row with its slug would inherit carol-sandbox and its history)"
    ) in capsys.readouterr().err
    assert checks.calls == [("vm", "carol", "us-west-2"), ("zulip", "carol@example.org")]
    assert run(paths, edit(SAME, "carol,Carol", "caro,Carol"), checks=checks) == 1
    assert "carol: a Zulip user has its address, renamed to caro?" in capsys.readouterr().err
    # a lookup that cannot be made refuses (fail closed)
    for kind in ("vm", "zulip", "invited"):
        assert run(paths, WITHOUT_CAROL, checks=FakeChecks(fail={kind})) == 1
        assert f"carol: {CANNOT}: {kind} lookup failed" in capsys.readouterr().err
    no_zuliprc = ri.LiveChecks(None, "MathAgents", {"workshop": "ws"}, make_ec2=FakeEc2)
    assert run(paths, WITHOUT_CAROL, checks=no_zuliprc) == 1
    assert f"carol: {CANNOT}: no --zuliprc" in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT


def test_refuses_removing_a_row_with_an_open_invitation(paths, capsys):
    """Its holder, joining later, would get the sandbox of whoever has the slug then. Only an
    e-mail change revokes the invitation itself (#322)."""
    checks = FakeChecks(invited=["erin@example.org"])
    assert run(paths, WITHOUT_ERIN, checks=checks) == 1
    assert (
        "refused: erin: an invitation to its address is open: its sender or a Zulip "
        "administrator revokes it first (Organization settings → Users → Invitations), then "
        "import again"
    ) in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT and checks.revoked == []


def test_refuses_removing_a_row_whose_launch_failed_half_way(paths, capsys):
    """`launch.py` records `region` right after `run_instances`; a later failure leaves no
    `host` or `ip`. Only EC2 knows (reviewer on #317)."""
    paths[0].write_text(edit(CURRENT, "erin-gh,,,,", "erin-gh,,,us-east-2,"))
    checks = FakeChecks(vms={("erin", "us-east-2")})
    assert run(paths, WITHOUT_ERIN, checks=checks) == 1
    assert (
        "refused: erin: a VM tagged participant=erin is in us-east-2: removing or renaming it is "
        "refused; tear it down first"
    ) in capsys.readouterr().err
    assert checks.calls == [("vm", "erin", "us-east-2")]
    # a row without a region is looked up where launch.py would have put it: --region
    checks = FakeChecks(vms={("carol", "eu-west-1")})
    assert run(paths, WITHOUT_CAROL, "--region", "eu-west-1", checks=checks) == 1
    assert "carol: a VM tagged participant=carol is in eu-west-1" in capsys.readouterr().err
    # a row from before slugs: its VM may carry the login, with its capitals (launch.legacy_tags)
    paths[0].write_text(CURRENT + ",Gina,Example,gina@example.org,,Gina-GH,,,,,,,,,,\n")
    checks = FakeChecks(vms={("Gina-GH", "us-west-2")})
    assert run(paths, SAME, checks=checks) == 1
    assert "gina-gh: a VM tagged participant=Gina-GH is in us-west-2" in capsys.readouterr().err
    assert checks.calls == [("vm", "gina-gh", "us-west-2"), ("vm", "Gina-GH", "us-west-2")]


def test_refuses_removing_a_row_whose_repository_or_login_holds_anything(paths, capsys):
    """Re-added for someone else, the slug would get `<org>/<slug>`, which `provision_repos.py`
    reuses with the work in it, and the old login's access or invitation (codex round 6)."""
    # codex's reproduction: provisioned (repo_status ok, an invitation pending), no VM, no Zulip
    gwen = "gwen,Gwen,Example,gwen@example.org,MathAgents/gwen,gwen-gh,,,,,,,,,ok,pending\n"
    paths[0].write_text(CURRENT + gwen)
    checks = FakeChecks()
    assert run(paths, SAME, checks=checks) == 1
    assert (
        "refused: gwen: provision_repos.py ran for it: removing or renaming it is refused (a new "
        "row with its slug would inherit its repository and the work in it); remove it by hand "
        "after teardown"
    ) in capsys.readouterr().err
    assert checks.calls == []  # the roster alone decides it
    # never provisioned, yet the recorded login holds something on the repository
    paths[0].write_text(CURRENT)
    for held, what in (("access", "has access to"), ("invited", "has an open invitation to")):
        checks = FakeChecks(holds={("erin", "erin-gh"): held})
        assert run(paths, WITHOUT_ERIN, checks=checks) == 1
        assert f"erin: its recorded login erin-gh {what} its repository" in capsys.readouterr().err
        assert checks.calls[-1] == ("github", "erin", "erin-gh")
    assert run(paths, WITHOUT_ERIN, checks=FakeChecks(fail={"github"})) == 1
    assert f"erin: {CANNOT}: github lookup failed" in capsys.readouterr().err
    # no repository, and provision_repos.py never ran: nothing is held
    assert run(paths, WITHOUT_ERIN, "--dry-run", checks=FakeChecks(no_repo={"erin"})) == 0
    assert "- erin\n" in capsys.readouterr().out


def test_a_malformed_recorded_login_proves_nothing(paths, capsys):
    """`provision_repos.grant_access(no_rebind=True)` refuses one; overwriting it unchecked would
    bypass that (codex round 6)."""
    paths[0].write_text(edit(CURRENT, ",erin-gh,", ",@erin-old,"))
    base = SAME.replace(",notes\n", ",notes,github\n")
    upload = edit(base, "erin@example.org,", "erin@example.org,,erin-new")
    checks = FakeChecks()
    assert run(paths, upload, checks=checks) == 1
    assert (
        "erin: GitHub change: cannot check @erin-old: not a GitHub login: a deployer fixes it in "
        "the roster first"
    ) in capsys.readouterr().err
    assert checks.calls == []  # never sent to GitHub
    assert run(paths, WITHOUT_ERIN, checks=FakeChecks()) == 1
    assert f"erin: {CANNOT}: not a GitHub login" in capsys.readouterr().err


# --------------------------------------------------------------------------------- regions


def test_regions(paths, capsys):
    regions = "".join(line + ",\n" for line in SAME.splitlines()).replace(
        ",notes,", ",notes,region"
    )
    # empty cells keep the recorded regions
    assert run(paths, regions) == 0
    assert "no changes" in capsys.readouterr().out
    # a workshop has one region (ADMIN §2.6): a row may name no other
    to_east = edit(regions, "early leaver,", "early leaver,us-east-2")
    assert run(paths, to_east) == 1
    assert "carol: region us-east-2 is not the workshop's, us-west-2" in capsys.readouterr().err
    # a VM's recorded region never changes
    moved = edit(regions, "alice@example.org,,", "alice@example.org,,us-east-2")
    assert run(paths, moved, "--region", "us-east-2") == 1
    assert f"alice: has a VM (ws-alice): {ri.REGION_KEPT}" in capsys.readouterr().err
    checks = FakeChecks()
    assert run(paths, to_east, "--region", "us-east-2", checks=checks) == 0
    assert '    region: "" -> "us-east-2"  (plain change: no VM in us-east-2)' in (
        capsys.readouterr().out
    )
    assert checks.calls == [("vm", "carol", "us-east-2")]
    assert rows(paths[0])["carol"]["region"] == "us-east-2"
    # a recorded region proves nothing about a VM: EC2 decides, in that region
    back = edit(regions, "early leaver,", "early leaver,us-west-2")
    assert run(paths, back, checks=FakeChecks(vms={("carol", "us-east-2")})) == 1
    assert (
        "carol: a VM tagged participant=carol is in us-east-2: its region never changes"
        in capsys.readouterr().err
    )
    assert run(paths, back, checks=FakeChecks(fail={"vm"})) == 1
    assert "carol: region change: cannot look its VM up: vm lookup failed" in (
        capsys.readouterr().err
    )
    assert run(paths, edit(regions, "erin@example.org,,", "erin@example.org,,us east")) == 2
    assert "erin: invalid region 'us east'" in capsys.readouterr().err


# --------------------------------------------------------------------------------- e-mails


def test_email_change_of_a_bound_row_is_a_rebind(paths, capsys):
    checks = FakeChecks()
    assert run(paths, edit(SAME, "alice@example.org", "alice.new@example.org"), checks=checks) == 1
    err = capsys.readouterr().err
    assert "alice: e-mail change of a row bound to Zulip user 101: a rebind" in err
    assert checks.calls == []  # the roster alone decides it
    assert paths[0].read_text() == CURRENT


def test_email_change_when_a_zulip_user_has_the_old_address_is_a_rebind(paths, capsys):
    checks = FakeChecks(users=["BOB@example.org"])
    assert run(paths, edit(SAME, "bob@example.org", "bob.b@example.org"), checks=checks) == 1
    assert (
        "bob: e-mail change: a Zulip user has the old address: a rebind" in capsys.readouterr().err
    )
    assert checks.calls == [("zulip", "bob@example.org")]
    assert paths[0].read_text() == CURRENT


REVOKES = "(not on Zulip; the apply first revokes the open invitation to the old address)"


def test_email_change_revokes_an_open_invitation_to_the_old_address(paths, capsys):
    """Until `!rollout`, the VM's `allow_emails` still admits the old address; joining, its
    holder would also get the sandbox (reviewer on #317). The apply revokes the invitation
    before it writes the roster, which drops its record; the dry run revokes nothing (#322)."""
    upload = edit(SAME, "bob@example.org", "bob.b@example.org")
    checks = FakeChecks(invited=["bob@example.org"])
    assert run(paths, upload, "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    assert f'    email: "bob@example.org" -> "bob.b@example.org"  {REVOKES}\n' in out
    assert '    zulip_invite: "sent 2026-10-28 channel 202" -> ""  (the old address\'s)\n' in out
    assert "dry run: nothing written" in out and "revoked" not in out
    assert checks.revoked == [] and paths[0].read_text() == CURRENT
    assert run(paths, upload, checks=checks) == 0
    out = capsys.readouterr().out
    assert "revoked: bob: 1 open invitation(s) to the old address\nwritten: " in out
    assert checks.revoked == ["bob@example.org"]
    new = rows(paths[0])
    assert (new["bob"]["email"], new["bob"]["zulip_invite"]) == ("bob.b@example.org", "")


def test_an_invitation_the_apply_cannot_revoke_refuses_the_import(paths, capsys):
    """Fail visibly (#322): the roster keeps the old address and its record. A revocation made
    before the failure stays, and is said; nothing is revoked when the roster changed."""

    class FailsForCarol(FakeChecks):
        def revoke_invitations(self, email):
            if email == "carol@example.org":
                raise RuntimeError("Zulip BAD_REQUEST (HTTP 400): No such invitation")
            return super().revoke_invitations(email)

    upload = edit(SAME, "bob@example.org", "bob.b@example.org")
    upload = edit(upload, "carol@example.org", "carol.c@example.org")
    checks = FailsForCarol(invited=["bob@example.org", "carol@example.org"])
    assert run(paths, upload, checks=checks) == 1
    captured = capsys.readouterr()
    assert "revoked: bob: 1 open invitation(s) to the old address\n" in captured.out
    assert (
        "refused: carol: cannot revoke the invitation to the old address: Zulip BAD_REQUEST "
        "(HTTP 400): No such invitation; its sender or a Zulip administrator revokes it first "
        "(Organization settings → Users → Invitations), then import again\nnothing written\n"
    ) in captured.err
    assert paths[0].read_text() == CURRENT and checks.revoked == ["bob@example.org"]

    def meanwhile():
        paths[0].write_text(CURRENT + "\n")

    checks = FakeChecks(invited=["bob@example.org"], during=meanwhile)
    assert run(paths, edit(SAME, "bob@example.org", "bob.b@example.org"), checks=checks) == 1
    assert "the roster changed during the import" in capsys.readouterr().err
    assert checks.revoked == []


def test_the_roster_is_checked_again_after_the_revocations_and_written_under_its_lock(
    paths, capsys, monkeypatch
):
    """#1406: the revocations are Zulip's calls, never made under the roster's lock, so a write
    by another script during them is caught by a second check, under it."""
    seen = writes_locked(monkeypatch, ri)
    upload = edit(SAME, "bob@example.org", "bob.b@example.org")

    class Meanwhile(FakeChecks):
        def revoke_invitations(self, email):
            paths[0].write_text(CURRENT + "\n")
            return super().revoke_invitations(email)

    assert run(paths, upload, checks=Meanwhile(invited=["bob@example.org"])) == 1
    out, err = capsys.readouterr()
    assert "revoked: bob: 1 open" in out
    assert "the roster changed during the import; nothing written" in err
    assert paths[0].read_text() == CURRENT + "\n" and seen == []
    assert run(paths, upload) == 0 and seen == [True]


def test_another_workshops_invitation_to_the_old_address_is_never_revoked(paths, tmp_path, capsys):
    """Review of #576: the provisioner's key is the server's, so `GET /invites` lists the other
    workshops' invitations too, and an address is unique only within a workshop. With another
    workshop's row at the old address, whose invitation is open can't be told, so the change is
    refused, for a deployer, whether or not this row records one: carol records none, and yet
    this workshop's may be open, sent with its answer lost (Codex round 1 on #576); bob records
    his own. Nothing is revoked, and an address no other workshop has is revoked as before."""
    other = tmp_path / "harvard.csv"
    other.write_text(
        "slug,first_name,email,zulip_invite,zulip_channel_id\n"
        "zoe,Zoe,Carol@example.org,sent 2026-10-28 channel 900,900\n"
        "yan,Yan,bob@example.org,,\n"
    )
    ws = ("--workshop-roster", f"harvard-2026={other}")
    for who in ("carol", "bob"):
        upload = edit(SAME, f"{who}@example.org", f"{who}.x@example.org")
        checks = FakeChecks(invited=[f"{who}@example.org"])
        assert run(paths, upload, *ws, checks=checks) == 1
        assert (
            f"refused: {who}: e-mail change: an invitation to the old address is open, and "
            "harvard-2026 has a row with that address: whose invitation it is can't be told "
            "here, so a deployer makes this change by hand"
        ) in capsys.readouterr().err
        assert checks.revoked == [] and paths[0].read_text() == CURRENT
    other.write_text("slug,first_name,email\nzoe,Zoe,zoe@example.org\n")  # no shared address
    checks = FakeChecks(invited=["carol@example.org"])
    upload = edit(SAME, "carol@example.org", "carol.x@example.org")
    assert run(paths, upload, *ws, checks=checks) == 0
    assert checks.revoked == ["carol@example.org"]


def test_email_change_of_an_unbound_unknown_address_is_a_plain_change(paths, capsys):
    """The day-of fix (ADMIN §2.5): nobody on Zulip has the old address, and no invitation to
    it is open."""
    upload = edit(SAME, "bob@example.org", "bob.b@example.org")
    upload = edit(upload, "carol@example.org", "carol.c@example.org")
    checks = FakeChecks(users=["bob.b@example.org"])  # bob joined under the right address
    assert run(paths, upload, checks=checks) == 0
    out = capsys.readouterr().out
    plain = (
        "(plain change: not on Zulip, and no open invitation to the old address that the "
        "provisioner sees)"
    )
    assert f'    email: "bob@example.org" -> "bob.b@example.org"  {plain}\n' in out
    assert f'    email: "carol@example.org" -> "carol.c@example.org"  {plain}\n' in out
    assert "next, new e-mails: !provision zulip bob carol, then !rollout VERSION bob carol" in out
    assert checks.calls == [
        ("zulip", "bob@example.org"),
        ("invited", "bob@example.org"),
        ("zulip", "carol@example.org"),
        ("invited", "carol@example.org"),
    ]
    assert '    zulip_invite: "sent 2026-10-28 channel 202" -> ""  (the old address\'s)\n' in out
    new = rows(paths[0])
    assert (new["bob"]["email"], new["bob"]["zulip_invite"]) == ("bob.b@example.org", "")
    assert new["bob"]["zulip_channel_id"] == "202"  # the sandbox stays the row's
    # provisioning then reads no invitation (#628): bob is `not on Zulip` until he joins
    report = zp.Report(slug="bob")
    zp.invite_state(new["bob"], report)
    assert (report.invite, report.email, report.notes) == ("not on Zulip", "bob.b@example.org", [])


def test_unchecked_email_change_fails_closed(paths, capsys):
    upload = edit(SAME, "carol@example.org", "carol.c@example.org")
    no_zuliprc = ri.LiveChecks(None, "MathAgents", {"workshop": "ws"}, make_ec2=FakeEc2)
    assert run(paths, upload, checks=no_zuliprc) == 1
    assert "carol: e-mail change: cannot check the old address: no --zuliprc" in (
        capsys.readouterr().err
    )
    for kind in ("zulip", "invited"):
        assert run(paths, upload, checks=FakeChecks(fail={kind})) == 1
        assert f"cannot check the old address: {kind} lookup failed" in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT


# --------------------------------------------------------------------------------- GitHub


def test_github_change_is_refused_while_the_old_login_holds_anything(paths, capsys):
    base = SAME.replace(",notes\n", ",notes,github\n")
    holds = {("alice", "alice-gh"): "access", ("bob", "bob-old"): "invited"}
    upload = edit(base, "alice@example.org,", "alice@example.org,,alice-new")
    assert run(paths, upload, checks=FakeChecks(holds=holds)) == 1
    err = capsys.readouterr().err
    assert "alice: GitHub change: alice-gh has access to the repository: a rebind" in err
    # an open invitation: provision_repos.py withdraws it only while the roster records the login
    upload = edit(base, "bob@example.org,", "bob@example.org,,bob-gh")
    assert run(paths, upload, checks=FakeChecks(holds=holds)) == 1
    assert "bob: GitHub change: bob-old has an open invitation to the repository: withdraw " \
        "it first" in capsys.readouterr().err  # fmt: skip
    # a repository the token does not see proves nothing once provision_repos.py ran
    assert run(paths, upload, checks=FakeChecks(no_repo={"bob"})) == 1
    assert "bob: GitHub change: cannot check bob-old: the token sees no repository " \
        "MathAgents/bob" in capsys.readouterr().err  # fmt: skip
    # nor does a lookup that fails (reviewer on #317: no plan-level test fed one)
    assert run(paths, upload, checks=FakeChecks(fail={"github"})) == 1
    assert "bob: GitHub change: cannot check bob-old: github lookup failed" in (
        capsys.readouterr().err
    )
    assert paths[0].read_text() == CURRENT


def test_github_change_is_a_plain_change_when_the_old_login_holds_nothing(paths, capsys):
    base = SAME.replace(",notes\n", ",notes,github\n")
    upload = edit(base, "bob@example.org,", "bob@example.org,,bob-gh")  # invitation withdrawn
    upload = edit(upload, "early leaver", "early leaver,carol-gh")
    upload = edit(upload, "erin@example.org,", "erin@example.org,,erin-real")
    upload = edit(upload, "alice@example.org,", "alice@example.org,,ALICE-GH")  # case only
    checks = FakeChecks(holds={("alice", "alice-gh"): "access"}, no_repo={"erin"})
    assert run(paths, upload, checks=checks) == 0
    out = capsys.readouterr().out
    assert '    github: "bob-old" -> "bob-gh"  (plain change: bob-old has no access and no ' \
        "open invitation)" in out  # fmt: skip
    assert '    github: "" -> "carol-gh"  (plain change: no login recorded)' in out
    assert '    github: "erin-gh" -> "erin-real"  (plain change: no repository yet, and ' \
        "provision_repos.py never ran for the row)" in out  # fmt: skip
    assert "next, new GitHub logins: !provision repos bob carol erin" in out
    assert "~ alice" not in out
    assert checks.calls == [("github", "bob", "bob-old"), ("github", "erin", "erin-gh")]
    assert rows(paths[0])["alice"]["github"] == "alice-gh"
    assert run(paths, edit(base, "erin@example.org,", "erin@example.org,,-bad")) == 2
    assert "erin: invalid GitHub login '-bad'" in capsys.readouterr().err


def test_a_login_given_as_a_handle_or_a_profile_url_is_the_login(paths, capsys):
    """`@alice` and `https://github.com/alice/` are what organizers copy; the import reads the
    login, as provision_repos.py reads the Zulip field (`normalize_login`, #327)."""
    base = SAME.replace(",notes\n", ",notes,github\n")
    upload = edit(base, "alice@example.org,", "alice@example.org,,@alice-gh")  # the recorded one
    upload = edit(upload, "early leaver", "early leaver,https://github.com/carol-gh/")
    upload += "dave,Dave,Example,dave@example.org,, @Dave-GH \n"
    checks = FakeChecks()
    assert run(paths, upload, checks=checks) == 0
    out = capsys.readouterr().out
    assert "~ alice" not in out and checks.calls == [("names",)]  # dave's slug (#1561)
    assert '    github: "" -> "carol-gh"  (plain change: no login recorded)' in out
    assert '    github: "Dave-GH"\n' in out
    new = rows(paths[0])
    assert [new[s]["github"] for s in ("alice", "carol", "dave")] == [
        "alice-gh",
        "carol-gh",
        "Dave-GH",
    ]
    paths[0].write_text(CURRENT)
    assert run(paths, edit(base, "erin@example.org,", "erin@example.org,,@")) == 0  # empty: kept
    assert "no changes: nothing to write" in capsys.readouterr().out
    assert run(paths, edit(base, "erin@example.org,", "erin@example.org,,github.com/a/b")) == 2
    assert "erin: invalid GitHub login 'a/b'" in capsys.readouterr().err


# ------------------------------------------------------------------------- upload and diff


@pytest.mark.parametrize(
    ("upload", "reason"),
    [
        ("slug,first_name,email\n,Nobody,nobody@example.org\n", "row 1: no slug"),
        # `slug_given` is `read_roster`'s own key: an uploaded column must not stand in for the
        # slug, nor may a slug come from `github` (reviewer on #317)
        ("slug,email,slug_given\n,x@example.org,1\n", "row 1: no slug"),
        ("slug,email,slug_given,github\n,y@example.org,1,Zed-GH\n", "row 1: no slug"),
        # words the admin grammar reads as keywords where a slug may stand (#323)
        ("slug,email\nall,a@example.org\n", "row 1: the slug 'all' is a keyword"),
        ("slug,email\nlean-shared,l@example.org\n", "the slug 'lean-shared' is a keyword"),
        ("slug,first_name,email\nfrank,Frank,\n", "frank: no e-mail"),
        ("slug,first_name\nfrank,Frank\n", "no email column"),
        ("slug,email,Email\nfrank,f@example.org,g@example.org\n", "a column name appears twice"),
        ("slug,email\nfrank,f@example\0.org\n", "row 1: a control character in email"),
        ("slug,email,notes\nfrank,f@example.org,a\x1b[2Jb\n", "control character in notes"),
        ("slug,email,notes\nfrank,f@example.org," + "x" * 200_000 + "\n", "field larger"),
        ("slug,email,notes\n" + "frank,f@example.org," + "x" * ri.MAX_UPLOAD_BYTES + "\n",
         "larger than"),
        # a kept VM's end, as `!keep-until` takes it (#570); a spreadsheet's own form is not
        ("slug,email,keep_until\nfrank,f@example.org,11/30/2026\n",
         "frank: keep_until '11/30/2026' is not a date like 2026-11-30, or 2026-11-30T15:00"),
        ("slug,email,keep_until\nfrank,f@example.org,2026-11-31\n", "frank: keep_until"),
    ],
)  # fmt: skip
def test_refuses_malformed_uploads(paths, capsys, upload, reason):
    assert run(paths, upload) == 2
    assert reason in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT


def test_a_new_row_may_not_take_another_workshops_or_a_retired_slug(paths, tmp_path, capsys):
    """Slugs are unique on the server for its whole life: reuse would hand the newcomer
    `<slug>-sandbox` and `<org>/<slug>` (ADMIN §2.1)."""
    retired = tmp_path / "retired-slugs.txt"
    retired.write_text("# nt-agents-2026, retired\nzoe\n\nOld-Slug  # by hand\n")
    other = tmp_path / "other.csv"
    other.write_text("slug,first_name,last_name,email\nyan,Yan,Example,yan@example.org\n")
    args = ("--retired", str(retired), "--workshop-roster", f"harvard-2026={other}")
    upload = SAME + (
        "zoe,Zoe,Example,zoe@example.org,\n"
        "yan,Yan,Other,yan.other@example.org,\n"
        "old-slug,Olga,Example,olga@example.org,\n"
    )
    assert run(paths, upload, *args) == 1
    err = capsys.readouterr().err
    assert "refused: zoe: a retired workshop's slug, never reused on the server" in err
    assert "refused: old-slug: a retired workshop's slug" in err
    assert (  # the workshop only: the bot adds its own hint (#347)
        "refused: yan is in harvard-2026; a slug is never shared between workshops (ADMIN §2.1)"
    ) in err
    assert ": ask " not in err and "@_**" not in err
    # what the admin bot reads in this very output to add its hint (`planning._TAKEN`, the
    # review of #506): the taken slug and its workshop, and no retired slug's line
    from zab.admin.planning import _TAKEN

    assert [found.group("slug", "ws") for found in _TAKEN.finditer(err)] == [
        ("yan", "harvard-2026")
    ]
    # a rename into one is a new row too; the workshop's own rows are not new
    assert run(paths, edit(SAME, "carol,Carol", "zoe,Carol"), *args) == 1
    assert "zoe: a retired workshop's slug" in capsys.readouterr().err
    assert run(paths, SAME, *args) == 0
    # inputs that cannot be read refuse everything
    assert run(paths, SAME, "--retired", str(tmp_path / "missing.txt")) == 2
    assert run(paths, SAME, "--workshop-roster", f"Bad Name={other}") == 2
    assert "expected WS=ROSTER" in capsys.readouterr().err
    assert paths[0].read_text() == CURRENT


def test_a_new_rows_slug_with_leftovers_is_warned_of_and_never_refused(tmp_path, capsys):
    """#1561, item 2: rows shaped like the admin suite's fixed ones, imported again into an empty
    roster (its setup empties `ws/`, A2) while their bots persist on Zulip. Each new row that
    something is named after gets a warning naming it, which `!provision zulip` may give the
    row, in the rule's words for a row added (`ADDED`), and nothing is refused; one read of the
    names (`test_live_names_…`: three GETs)."""
    roster, up = tmp_path / "roster.csv", tmp_path / "upload.csv"
    upload = "slug,first_name,last_name,email\n" + "".join(
        f"zab-test-{s},{s.upper()},Example,{s}@example.org\n" for s in "abcd"
    )
    (tmp_path / "out" / "zab-test-c").mkdir(parents=True)  # a key left by hand
    (tmp_path / "out" / "zab-test-c" / "claude.zuliprc").write_text("[api]\n")
    bots = ("Claude · zab-test-a", "Codex · zab-test-a")
    checks = FakeChecks(bots=bots, streams=("zab-test-b-sandbox",))
    assert run((roster, up), upload, "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    assert out.startswith("roster import: 4 added, 0 changed, 0 removed, 0 unchanged\nwarning: ")
    for slug, what in (
        ("a", "a bot named Codex · zab-test-a exists"),
        ("b", "#zab-test-b-sandbox exists"),
        ("c", "its claude bot's key is in out/zab-test-c/"),
    ):
        assert f"\nwarning: {ri.leftover(f'zab-test-{slug}', what, ri.ADDED)}\n" in out
    assert "warning: zab-test-d" not in out and checks.calls == [("names",)]
    assert run((roster, up), upload, checks=checks) == 0  # written, warned again
    assert "written: " in capsys.readouterr().out and len(rows(roster)) == 4
    # once imported (Codex on #1584): the row warned of for a key in out/ is refused, as a
    # provisioned row is; the rows warned of for a bot or a sandbox alone go, with the warning
    without_c = upload.replace("zab-test-c,C,Example,c@example.org\n", "")
    assert run((roster, up), without_c, checks=checks) == 1
    held = f"refused: zab-test-c: its claude bot's key is in out/zab-test-c/: {ri.ON_ZULIP}"
    assert held in capsys.readouterr().err
    cd_only = "slug,first_name,last_name,email\nzab-test-c,C,Example,c@example.org\n"
    cd_only += "zab-test-d,D,Example,d@example.org\n"
    assert run((roster, up), cd_only, "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    assert "\n- zab-test-a\n- zab-test-b\n" in out
    assert "warning: zab-test-a: a bot named Codex · zab-test-a exists: " in out
    assert "warning: zab-test-b: #zab-test-b-sandbox exists: " in out
    # names that can't be read (a rig without the provisioner's key, Q9): one warning
    roster.unlink()
    assert run((roster, up), upload, "--dry-run", checks=FakeChecks(fail={"names"})) == 0
    assert (
        "\nwarning: what is named after the slugs of the rows it adds or takes out can't be "
        "checked: names lookup failed\n"
    ) in capsys.readouterr().out


#: `dave`, never launched: no `host`, `ip` or `instance`, nobody bound, no repository; `{}` is
#: his `zulip_channel_id` (`!provision zulip` records it)
DAVE = "dave,Dave,Example,dave@example.org" + "," * 9 + "{}" + "," * 3 + "\n"
KEY = "key is in out/dave/"


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_an_added_rows_out_that_cant_be_read_is_a_warning(tmp_path, capsys):
    """#1561: main read nothing of a new row, so an `out/<slug>/` this run can't search is a
    warning for it, never a refusal, while a row taken out is refused for it (#1583)."""
    roster, up = tmp_path / "roster.csv", tmp_path / "upload.csv"
    keys = tmp_path / "out" / "zab-test-a"
    keys.mkdir(parents=True)
    keys.chmod(0)
    try:
        upload = "slug,first_name,last_name,email\nzab-test-a,Ada,Example,ada@example.org\n"
        assert run((roster, up), upload, "--dry-run", checks=FakeChecks()) == 0
    finally:
        keys.chmod(0o700)
    out = capsys.readouterr().out
    assert "\nwarning: zab-test-a: what is named after its slug can't be checked: [Errno 13]" in out


def test_an_added_row_and_a_row_taken_out_are_warned_of_by_one_rule(paths, capsys):
    """#1561: a bot or a sandbox by name alone, for a row added and for a row taken out, in one
    rule's words (`leftover`, with `ADDED` and `TAKEN_OUT`), from one read of the names."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    upload = SAME + "frank,Frank,Example,frank@example.org,\n"
    checks = FakeChecks(bots=("Codex · dave", "Codex · frank"))
    assert run(paths, upload, "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    added = ri.leftover("frank", "a bot named Codex · frank exists", ri.ADDED)
    gone = ri.leftover("dave", "a bot named Codex · dave exists", ri.TAKEN_OUT)
    assert f"\nwarning: {added}\nwarning: {gone}\n" in out
    assert checks.calls.count(("names",)) == 1


def test_an_added_rows_key_is_warned_of_before_a_bot_of_its_name(paths, capsys):
    """Codex on #1584: a row added with a bot by name and a key of the other kind in `out/`
    is warned of for the key, which refuses its removal once it is imported, not for the bot
    that `holds`' order yields first."""
    keys = out_dir(paths) / "frank"
    keys.mkdir(parents=True)
    (keys / "claude.zuliprc").write_text("[api]\n")
    checks = FakeChecks(bots=("Codex · frank",))
    assert run(paths, SAME + "frank,Frank,Example,frank@example.org,\n", checks=checks) == 0
    key = "its claude bot's key is in out/frank/"
    assert f"\nwarning: {ri.leftover('frank', key, ri.ADDED)}\n" in capsys.readouterr().out
    assert run(paths, SAME, checks=checks) == 1  # once imported: refused for that key
    assert f"refused: frank: {key}: {ri.ON_ZULIP}\n" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("channel", "key", "held"),
    [
        # `!provision zulip` ran before his launch, or `!retire dave unsynced` after it (its bots
        # deactivated, their keys left in out/): a key, the sandbox recorded
        ("205", "codex", f"its codex bot's {KEY}"),
        ("", "claude", f"its claude bot's {KEY}"),
        # its `zulip_channel_id` alone (out/ emptied by hand)
        ("205", None, "its sandbox is recorded (zulip_channel_id 205)"),
    ],
)  # fmt: skip
def test_a_row_whose_records_show_bots_or_a_sandbox_stays(paths, capsys, channel, key, held):
    """#1561, item 1, as decided (7852642936 on #1583): what the row's own records show
    (`on_zulip` without the names), in `holds`' words, so that no new row with the slug gets
    what this workshop made for it. Left out and renamed alike, refused with `ON_ZULIP`, nothing
    written, before an open invitation's line, with no read of Zulip, EC2 or GitHub."""
    paths[0].write_text(CURRENT + DAVE.format(channel))
    if key:
        (out_dir(paths) / "dave").mkdir(parents=True)
        (out_dir(paths) / "dave" / f"{key}.zuliprc").write_text("[api]\n")
    renamed = SAME + "david,Dave,Example,dave@example.org,\n"
    for upload, hint in ((SAME, ""), (renamed, ", renamed to david?")):
        named = {"bots": ("Codex · dave",), "streams": ("dave-sandbox",)}
        checks = FakeChecks(invited=["dave@example.org"], **named)
        assert run(paths, upload, checks=checks) == 1
        err = capsys.readouterr().err
        assert f"refused: dave: {held}{hint}: {ri.ON_ZULIP}\nnothing written\n" in err
        assert checks.calls == []
    assert paths[0].read_text() == CURRENT + DAVE.format(channel)


#: What follows a leftover's words for a row taken out (`ri.leftover`)
GOES = f"{ri.LEFTOVER}; {ri.TAKEN_OUT}"


@pytest.mark.parametrize(
    ("bots", "streams", "what"),
    [
        # a bot by name alone, any owner's, in any case: an emptied out/, a bot made by hand
        (("CLAUDE · Dave",), (), "a bot named Claude · dave exists"),
        (("Claude · dave", "Codex · dave"), ("dave-sandbox",), "a bot named Codex · dave exists"),
        # a sandbox by name alone
        ((), ("Dave-Sandbox",), "#dave-sandbox exists"),
    ],
)  # fmt: skip
def test_a_bot_or_a_sandbox_by_name_alone_is_warned_of_and_the_row_goes(
    paths, capsys, bots, streams, what
):
    """Decision 7852642936 on #1583: with nothing recorded for the row, a bot or a sandbox of its
    slug's name is a leftover of the slug's earlier life, which the row doesn't hold and which
    exists with or without it. Left out or renamed, it goes, as on main, after the row's other
    checks, with a warning under the counts; the names read once, last."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    renamed = SAME + "david,Dave,Example,dave@example.org,\n"
    for upload, hint, line in (
        (SAME, "", "- dave\n"),
        (renamed, ", renamed to david?", "+ david\n"),
    ):
        checks = FakeChecks(bots=bots, streams=streams)
        assert run(paths, upload, "--dry-run", checks=checks) == 0
        out = capsys.readouterr().out
        assert f"\nwarning: dave: {what}{hint}: {GOES}\n" in out and line in out
        assert out.startswith("roster import: ") and out.count("warning: ") == 1
        assert checks.calls == [
            ("vm", "dave", "us-west-2"),
            ("zulip", "dave@example.org"),
            ("invited", "dave@example.org"),
            ("names",),
        ]
    assert run(paths, SAME, checks=FakeChecks(bots=bots, streams=streams)) == 0  # written
    assert "dave" not in rows(paths[0]) and "warning: dave: " in capsys.readouterr().out


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
@pytest.mark.parametrize("meanwhile", ["a key", "out/ unreadable"])
@pytest.mark.parametrize("names", ["read", "failing"])
def test_records_found_when_the_names_are_read_refuse(paths, capsys, meanwhile, names):
    """Codex on #1583: `leftovers` reads the records again with the names and refuses what it
    finds there, as `removal` would, never with a warning: a key written since `removal` read
    none, after a bot's name in `holds`' order too, or records it can't read now; and so
    when the names read fails (`names_or_none`), whose one warning would let the row go."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    keys = out_dir(paths) / "dave"
    keys.mkdir(parents=True)

    def during():  # once `removal` has read the records: its first live lookup is EC2's
        if meanwhile == "a key":
            (keys / "claude.zuliprc").write_text("[api]\n")
        else:
            keys.chmod(0)

    fail = {"names"} if names == "failing" else set()
    checks = FakeChecks(bots=("Codex · dave",), during=during, fail=fail)
    try:
        assert run(paths, SAME, checks=checks) == 1
    finally:
        keys.chmod(0o700)
    err = capsys.readouterr().err
    said = f"its claude bot's {KEY}: {ri.ON_ZULIP}" if meanwhile == "a key" else f"{CANNOT}: [Errno"
    assert f"refused: dave: {said}" in err and "nothing written" in err and "warning" not in err
    assert checks.calls[-1] == ("names",)


#: Rows J and M of #1583's case table: `dave` with an `instance` alone, or excluded
JM = "slug,first_name,last_name,email,region,instance,excluded\n"
JM_DAVE = "dave,Dave,Example,dave@example.org,us-west-2,{},{}\n"


def test_an_instance_or_an_exclusion_with_a_bot_by_name_is_decided_as_on_main(paths, capsys):
    """#1583's table, J and M with a bot by name alone: EC2 decides an `instance` alone, with
    main's line, the names never read; with no VM, and for an excluded row, the row goes with
    the warning."""
    head = "slug,first_name,last_name,email\n"
    paths[0].write_text(JM + JM_DAVE.format("i-0123456789abcdef0", ""))
    checks = FakeChecks(vms={("dave", "us-west-2")}, bots=("Codex · dave",))
    assert run(paths, head, checks=checks) == 1
    refused = f"refused: dave: a VM tagged participant=dave is in us-west-2: {TEARDOWN}\n"
    assert refused in capsys.readouterr().err and checks.calls == [("vm", "dave", "us-west-2")]
    for cells in (("i-0123456789abcdef0", ""), ("", "yes")):
        paths[0].write_text(JM + JM_DAVE.format(*cells))
        assert run(paths, head, "--dry-run", checks=FakeChecks(bots=("Codex · dave",))) == 0
        out = capsys.readouterr().out
        assert "- dave\n" in out, cells
        assert f"warning: dave: a bot named Codex · dave exists: {GOES}\n" in out, cells


def test_out_alone_or_another_slugs_names_hold_nothing(paths, capsys):
    """#1561, as `holds`: `out/<slug>/` with no key in it holds nothing (`zulip_provision.py`
    writes only its keys there), nor a bot or a sandbox of another slug's name: the row goes,
    after every check."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    (out_dir(paths) / "dave").mkdir(parents=True)
    checks = FakeChecks(bots=("Claude · dave2", "Codex · bob"), streams=("dave2-sandbox",))
    assert run(paths, SAME, "--dry-run", checks=checks) == 0
    out = capsys.readouterr().out
    assert "- dave\n" in out and "warning:" not in out
    assert checks.calls == [
        ("vm", "dave", "us-west-2"),
        ("zulip", "dave@example.org"),
        ("invited", "dave@example.org"),
        ("names",),
    ]


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
def test_an_out_dir_that_cant_be_searched_refuses(paths, capsys):
    """Fail closed (#1561): the records can't be read, so the row is refused; `Path.exists` reads
    a directory it can't search as nothing from Python 3.14, so `found` stats it."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    (out_dir(paths) / "dave").mkdir(parents=True)
    (out_dir(paths) / "dave").chmod(0)
    try:
        assert run(paths, SAME) == 1
    finally:
        (out_dir(paths) / "dave").chmod(0o700)
    assert f"refused: dave: {CANNOT}: [Errno 13] Permission denied" in capsys.readouterr().err


#: The kinds of a path that can't be read (#1587), as `unreadable` makes them: the one of mode 0
#: skips as root
ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root searches any directory")
UNREADABLE = ("a loop", pytest.param("can't be searched", marks=ROOT), "a file")


@contextlib.contextmanager
def unreadable(path: pathlib.Path, how: str) -> Iterator[None]:
    """`path` made unreadable `how`, as only a hand on the server leaves it (#1587): a symbolic
    link to itself, a directory of mode 0 (restored after), or a file where a directory goes."""
    if how == "a loop":
        path.symlink_to(path)
    elif how == "a file":
        path.write_text("")
    else:
        path.mkdir()
        path.chmod(0)
    try:
        yield
    finally:
        if how == "can't be searched":
            path.chmod(0o700)


def beside(out: pathlib.Path, legacy: str) -> None:
    """`out/<legacy>/`, empty, beside the slug's directory that a test makes unreadable next;
    skipped on a file system that takes the two spellings for one name, as a Mac's does by
    default, where no legacy directory is ever beside `out/<slug>/` (Codex round 1 on #1613)."""
    (out / legacy).mkdir(parents=True)
    if (out / legacy.lower()).exists():
        (out / legacy).rmdir()
        pytest.skip(f"a case-insensitive file system: out/{legacy}/ is out/{legacy.lower()}/")


#: `dave` with a login from before slugs, whose keys may be in the legacy `out/Dave/`
DAVE_LOGIN = "dave,Dave,Example,dave@example.org,,Dave" + "," * 10 + "\n"


@pytest.mark.parametrize("how", UNREADABLE)
@pytest.mark.parametrize("where", ["dave", "Dave"])
def test_a_key_directory_that_cant_be_read_refuses(paths, capsys, where, how):
    """#1587 (Codex on #1583): each path the records' reading resolves, `out/<slug>/`, the
    legacy `out/<login>/` (`keys_dir`) and the keys in them, raises on any error but a missing
    path (`found`), so the removal is refused. Main read a loop and a file as missing, and fell
    back from `out/dave/` to the legacy directory, or from it to the missing `out/dave/`, which
    held no key; a directory it can't search refused there already, at its key."""
    paths[0].write_text(CURRENT + DAVE_LOGIN)
    out_dir(paths).mkdir()
    if where == "dave":
        beside(out_dir(paths), "Dave")  # main fell back to it from `out/dave/`
    with unreadable(out_dir(paths) / where, how):
        assert run(paths, SAME) == 1
    err = capsys.readouterr().err
    assert f"refused: dave: {CANNOT}: [Errno " in err and "nothing written" in err
    assert "dave" in rows(paths[0])


def test_reserved_slugs_are_the_grammars():
    """A copy of `zab.admin.grammar.RESERVED`: the `workshop/` scripts do not import `zab.admin`.
    The second half runs once the grammar (#323) is on the branch."""
    assert ri.RESERVED_SLUGS == {
        "all", "spares", "hold", "protect", "lean-shared", "restart-codex", "invites-only",
        "no-invite", "unsynced", "steer", "idle-stop", "multi-party", "raw-log", "export",
        "every-workshop",  # #995
        "unmentioned", "claude-effort",  # !rollout's (#1098)
        "if-idle",  # #996
    }  # fmt: skip
    for slug in ri.RESERVED_SLUGS:  # each passes the slug pattern: only this check stops it
        ri.validate_row({"slug": slug})
    grammar = pytest.importorskip("zab.admin.grammar")
    assert ri.RESERVED_SLUGS == grammar.RESERVED


def test_the_diff_shows_every_invisible_character(paths, capsys):
    """A participant-supplied name or note must not reorder or break the lines an organizer
    approves (reviewer on #317): line separators, bidi controls, zero-width characters."""
    upload = SAME.replace(",notes\n", ",notes,x\u202eevil\n", 1) + (
        "dave,Dave\u2028- alice,Ex,dave@exam\u200bple.org,x\u202egro.elpmaxe@evE\u202c\n"
    )
    assert run(paths, upload, "--dry-run") == 0
    out = capsys.readouterr().out
    assert '    first_name: "Dave\\u2028- alice"\n' in out
    assert '    email: "dave@exam\\u200bple.org"\n' in out
    assert '    notes: "x\\u202egro.elpmaxe@evE\\u202c"\n' in out
    assert "not roster input: x\\u202eevil" in out
    assert not any(ch in out for ch in "\u2028\u2029\u200b\u202c\u202e")


def test_refuses_when_the_roster_changes_during_the_import(paths, capsys):
    def meanwhile():
        if paths[0].read_text() == CURRENT:  # another script records a launch
            paths[0].write_text(edit(CURRENT, "erin-gh,,,", "erin-gh,ws-erin,203.0.113.12,"))

    upload = edit(SAME, "carol@example.org", "carol.c@example.org")
    assert run(paths, upload, checks=FakeChecks(during=meanwhile)) == 1
    assert "the roster changed during the import; nothing written" in capsys.readouterr().err
    assert "ws-erin" in paths[0].read_text()
    assert not (paths[0].parent / "roster.csv.bak").exists()


# ------------------------------------------------------------------------- the live checks


class FakeZulipAdmin:
    instances: ClassVar[list[FakeZulipAdmin]] = []
    users_answer: ClassVar[list[dict]] = []
    bots_answer: ClassVar[list[dict]] = []
    streams_answer: ClassVar[list[dict]] = []
    refuse: ClassVar[set[int]] = set()  # invitation ids `DELETE /invites/{id}` refuses
    fail: ClassVar[set[str]] = set()  # the reads that fail

    def __init__(self, site, email, key):
        self.listed, self.closed, self.revoked = 0, False, []
        self.reads: list[str] = []
        FakeZulipAdmin.instances.append(self)

    def _read(self, what):
        self.reads.append(what)
        if what in FakeZulipAdmin.fail:
            raise zp.ZulipAdminError("RATE_LIMIT_HIT", 429, f"GET /{what}: rate limited")

    def users(self):
        self.listed += 1
        self._read("users")
        return FakeZulipAdmin.users_answer

    def bots(self):
        self._read("bots")
        return FakeZulipAdmin.bots_answer

    def streams(self):
        self._read("streams")
        return FakeZulipAdmin.streams_answer

    def invites(self):
        self._read("invites")
        return [
            {"id": 5, "email": "Pending@example.org", "expiry_date": None, "is_multiuse": False},
            {"id": 6, "email": "gone@example.org", "expiry_date": 1, "is_multiuse": False},  # past
            {"id": 7, "email": "", "expiry_date": None, "is_multiuse": True},
            {"id": 8, "email": "pending@example.org", "expiry_date": None, "is_multiuse": False},
        ]

    def revoke_invite(self, invite_id):
        if invite_id in FakeZulipAdmin.refuse:
            raise zp.ZulipAdminError("BAD_REQUEST", 400, "Must be an organization administrator")
        self.revoked.append(invite_id)

    def close(self):
        self.closed = True


@pytest.fixture
def zulip(monkeypatch):
    FakeZulipAdmin.instances, FakeZulipAdmin.refuse, FakeZulipAdmin.fail = [], set(), set()
    FakeZulipAdmin.users_answer = FakeZulipAdmin.bots_answer = FakeZulipAdmin.streams_answer = []
    monkeypatch.setattr(ri, "ZulipAdmin", FakeZulipAdmin)
    monkeypatch.setattr(ri, "load_zuliprc", lambda path: ("https://z.example.org", "p@x", "k"))
    return FakeZulipAdmin


def test_live_zulip_checks(zulip):
    zulip.users_answer = [
        {"user_id": 1, "delivery_email": "Old@Example.org", "is_active": False},
        {"user_id": 2, "email": "legacy@example.org"},  # no `delivery_email` key: an old server
        {"user_id": 3, "is_bot": True, "delivery_email": None, "email": "bot@example.org"},
    ]
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    # deactivated users count: they may have used the bots before
    assert live.zulip_user(" old@example.org ") is True
    assert live.zulip_user("legacy@example.org") is True
    assert live.zulip_user("nobody@example.org") is False
    assert live.zulip_invited("pending@example.org") is True
    assert live.zulip_invited("gone@example.org") is False
    (admin,) = zulip.instances  # one listing, closed
    assert (admin.listed, admin.closed) == (1, True)
    with pytest.raises(LookupError, match="no --zuliprc"):
        ri.LiveChecks(None, "MathAgents", {"workshop": "ws"}).zulip_user("old@example.org")


def test_live_names_are_three_reads_and_share_the_listing(zulip):
    """#1561: `GET /users`, `GET /bots` and `GET /streams`, each once, whatever asks; the
    listing is the address checks' too, which then read only `GET /invites`."""
    zulip.users_answer = [
        {"user_id": 3, "is_bot": True, "full_name": "Claude · Dave", "email": "c@example.org"},
        {"user_id": 1, "delivery_email": "old@example.org", "full_name": "Codex · bob"},  # human
    ]
    zulip.bots_answer = [{"full_name": "Codex · dave", "username": "x@example.org"}]
    zulip.streams_answer = [{"stream_id": 9, "name": "dave-sandbox"}]
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    assert live.names() == (frozenset({"claude · dave", "codex · dave"}), zulip.streams_answer)
    assert live.names() is live.names() and live.zulip_user("old@example.org") is True
    assert [read for admin in zulip.instances for read in admin.reads] == [
        "users",
        "bots",
        "streams",
        "invites",
    ]
    assert all(admin.closed for admin in zulip.instances)
    with pytest.raises(LookupError, match="no --zuliprc"):
        ri.LiveChecks(None, "MathAgents", {"workshop": "ws"}).names()


def reads(zulip):
    return [read for admin in zulip.instances for read in admin.reads]


def test_names_that_cant_be_read_are_one_warning_and_a_read_is_made_once(zulip, paths, capsys):
    """Decision 7852642936 on #1583: a failed `GET /bots` or `GET /streams` refuses nothing, one
    warning for every row taken out; each read is made once a run (Codex round 3), every client
    closed. A failed `GET /invites` still refuses, for the address check, as on main."""
    paths[0].write_text(CURRENT + DAVE.format(""))
    zulip.fail, FakeEc2.instances = {"streams"}, []
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"}, make_ec2=FakeEc2)
    upload = SAME.replace("carol,Carol,Example,carol@example.org,early leaver\n", "")
    assert run(paths, upload, "--dry-run", checks=live) == 0
    out = capsys.readouterr().out
    assert "\n- carol\n- dave\n" in out and out.count("warning: ") == 1
    assert (
        "\nwarning: what is named after the slugs of the rows it adds or takes out can't be "
        "checked: "
        "Zulip RATE_LIMIT_HIT (HTTP 429): GET /streams: rate limited\n"
    ) in out
    assert reads(zulip) == ["users", "invites", "bots", "streams"]
    zulip.fail, zulip.instances = {"invites"}, []
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    for _ in range(2):
        with pytest.raises(zp.ZulipAdminError, match="GET /invites"):
            live.zulip_invited("carol@example.org")
    assert reads(zulip) == ["users", "invites"] and all(a.closed for a in zulip.instances)


def test_a_failed_listing_is_requested_once(zulip, paths, capsys):
    """Codex round 4 on #1583: `GET /users` failing is requested once a run, whichever read asks
    first, as `_once` keeps a read's failure. An upload with an e-mail change and a removal is
    refused for both, after that one request."""
    zulip.fail, FakeEc2.instances = {"users"}, []
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    for check in (lambda: live.zulip_user("a@example.org"), live.names, live.names):
        with pytest.raises(zp.ZulipAdminError, match="GET /users"):
            check()
    assert reads(zulip) == ["users"]
    zulip.instances = []
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"}, make_ec2=FakeEc2)
    upload = edit(WITHOUT_ERIN, "carol@example.org", "carol.c@example.org")
    assert run(paths, upload, checks=live) == 1
    err = capsys.readouterr().err
    failed = "Zulip RATE_LIMIT_HIT (HTTP 429): GET /users: rate limited"
    assert f"refused: carol: e-mail change: cannot check the old address: {failed}\n" in err
    assert f"refused: erin: {CANNOT}: {failed}\n" in err
    assert reads(zulip) == ["users"]


def test_live_revocation_takes_the_ids_the_check_listed(zulip):
    """`DELETE /invites/{id}` for each open invitation to the address in the listing the checks
    read, with a client of its own, closed (#322); none for an address without one."""
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    assert live.zulip_invited("PENDING@example.org") is True
    assert live.revoke_invitations(" Pending@Example.org ") == 2
    listing, revoking = zulip.instances
    assert revoking.revoked == [5, 8] and revoking.closed and listing.listed == 1
    assert live.revoke_invitations("gone@example.org") == 0 and len(zulip.instances) == 2
    zulip.refuse = {8}
    with pytest.raises(zp.ZulipAdminError, match="Must be an organization administrator"):
        live.revoke_invitations("pending@example.org")
    assert zulip.instances[-1].closed


def test_the_client_revokes_by_id(monkeypatch):
    """`ZulipAdmin.revoke_invite`: `DELETE /api/v1/invites/{id}`, the id an integer."""
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        return zp.httpx.Response(200, json={"result": "success", "msg": ""})

    admin = zp.ZulipAdmin(
        "https://z.example.org", "p@x", "k", transport=zp.httpx.MockTransport(handler)
    )
    admin.revoke_invite(42)
    with pytest.raises(ValueError):
        admin.revoke_invite("../users")
    admin.close()
    assert seen == [("DELETE", "/api/v1/invites/42")]


def test_a_hidden_address_makes_the_zulip_lookup_fail_closed(zulip):
    """A null `delivery_email` is an address the key cannot see, and `email` then synthetic
    (DECISIONS, 2026-10-04): that user might be anyone (reviewer on #317)."""
    zulip.users_answer = [
        {"user_id": 1, "delivery_email": "old@example.org"},
        {"user_id": 7, "delivery_email": None, "email": "user7@zulip.example.org"},
    ]
    live = ri.LiveChecks("prov.zuliprc", "MathAgents", {"workshop": "ws"})
    with pytest.raises(LookupError, match=r"1 user\(s\) hide their address from this key"):
        live.zulip_user("alice@example.org")
    with pytest.raises(LookupError):
        live.zulip_user("user7@zulip.example.org")  # the synthetic address proves nothing


def test_live_github_check(monkeypatch):
    monkeypatch.setattr(ri, "github_token", lambda env: env["GH_TOKEN"])
    env = {"GH_TOKEN": "fake-for-tests"}
    live = ri.LiveChecks(None, "MathAgents", {"workshop": "ws"}, env=env)
    monkeypatch.setattr(ri.StrictGitHub, "hold", lambda self, org, name, login: (org, name))
    assert live.github_hold("alice", "alice-gh") == ("MathAgents", "alice")
    assert live._github._token == env["GH_TOKEN"]


class FakeEc2:
    """`aws_common.Ec2.find_instances`, on a few instances (every region's, for simplicity)."""

    made: ClassVar[list[str]] = []
    instances: ClassVar[list[dict]] = []

    def __init__(self, region):
        self.region = region
        self.calls: list[tuple] = []
        FakeEc2.made.append(region)

    def find_instances(self, tags, states):
        self.calls.append((tags, states))
        return [
            i
            for i in FakeEc2.instances
            if i["Region"] == self.region
            and i["State"]["Name"] in states
            and all({t["Key"]: t["Value"] for t in i["Tags"]}.get(k) == v for k, v in tags.items())
        ]


def instance(slug, region, state="running", workshop="harvard-2026"):
    tags = [{"Key": "workshop", "Value": workshop}, {"Key": "participant", "Value": slug}]
    return {"Region": region, "State": {"Name": state}, "Tags": tags}


def test_live_vm_check():
    FakeEc2.made = []
    FakeEc2.instances = [
        instance("carol", "us-east-2", "stopped"),
        instance("erin", "us-east-2", "terminated"),
        instance("frank", "us-east-2", workshop="another"),
        instance("dave", "us-west-2", "pending"),
    ]
    live = ri.LiveChecks(None, "MathAgents", {"workshop": "harvard-2026"}, make_ec2=FakeEc2)
    assert live.vm("carol", "us-east-2") is True  # stopped still counts
    assert live.vm("erin", "us-east-2") is False  # terminated does not
    assert live.vm("frank", "us-east-2") is False  # another workshop's
    assert live.vm("dave", "us-east-2") is False and live.vm("dave", "us-west-2") is True
    assert FakeEc2.made == ["us-east-2", "us-west-2"]  # one client per region
    tags, states = live._ec2["us-east-2"].calls[0]
    assert tags == {"workshop": "harvard-2026", "participant": "carol"}
    assert "terminated" not in states and {"stopped", "shutting-down"} <= set(states)


def test_the_workshop_tag_and_region_come_from_the_command_line(paths, capsys, monkeypatch, zulip):
    seen = {}

    class Recording(ri.LiveChecks):
        def __init__(self, zuliprc, org, scope, **kw):
            seen["scope"] = scope
            super().__init__(zuliprc, org, scope, make_ec2=FakeEc2)

    monkeypatch.setattr(ri, "LiveChecks", Recording)
    FakeEc2.made, FakeEc2.instances = [], [instance("carol", "eu-west-1", workshop="w2")]
    args = ["--roster", str(paths[0]), "--input", str(paths[1]), "--tag", "workshop=w2"]
    args += ["--out-dir", str(out_dir(paths)), "--zuliprc", "prov.zuliprc"]
    paths[1].write_text(WITHOUT_CAROL)
    assert with_scope(ri.main, [*args, "--region", "eu-west-1"]) == 1
    assert seen["scope"] == {"workshop": "w2"} and FakeEc2.made == ["eu-west-1"]
    assert "carol: a VM tagged participant=carol is in eu-west-1" in capsys.readouterr().err
    assert with_scope(ri.main, [*args, "--tag", "participant=x"]) == 2
    assert with_scope(ri.main, [*args, "--region", "us west"]) == 2


def github_answers(routes):
    """A `urlopen` for `GitHub`: path -> (status, payload); anything else is a test error."""

    def urlopen(req, timeout):
        path = req.full_url.removeprefix("https://api.github.com")
        status, payload = routes[path]
        body = io.BytesIO(json.dumps(payload).encode())
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "error", {}, body)
        body.status = status
        return body

    return urlopen


REPO = "/repos/MathAgents/bob"
PERM = REPO + "/collaborators/bob-old/permission"
INVITES = REPO + "/invitations?per_page=100&page=1"  # every page read (#1352)


def invitation(login, *, expired=False):
    return {"id": 7, "invitee": {"login": login}, "expired": expired}


@pytest.mark.parametrize(
    ("routes", "held"),
    [
        ({PERM: (200, {"permission": "write"})}, "access"),
        ({PERM: (200, {"permission": "read"})}, "access"),
        ({PERM: (200, {"permission": "none"}), INVITES: (200, [invitation("Bob-Old")])}, "invited"),
        ({PERM: (200, {"permission": "none"}),
          INVITES: (200, [invitation("bob-old", expired=True), invitation("bob-gh")])}, ""),
        # a 404 for a login GitHub does not know: it holds nothing
        ({PERM: (404, {}), "/users/bob-old": (404, {}), INVITES: (200, [])}, ""),
    ],
)  # fmt: skip
def test_strict_github_hold(routes, held):
    gh = ri.StrictGitHub("fake-for-tests", urlopen=github_answers({REPO: (200, {}), **routes}))
    assert gh.hold("MathAgents", "bob", "bob-old") == held


@pytest.mark.parametrize(
    ("routes", "error"),
    [
        ({REPO: (404, {})}, ri.NoRepository),  # does not exist, or the token cannot see it
        # a 404 for a login that exists: the token may lack the permission (codex round 1)
        ({PERM: (404, {}), "/users/bob-old": (200, {"login": "bob-old"})}, ri.GitHubError),
        ({PERM: (403, {"message": "Resource not accessible"})}, ri.GitHubError),
        ({PERM: (200, {"permission": "none"}), INVITES: (404, {})}, ri.GitHubError),
    ],
)  # fmt: skip
def test_strict_github_hold_fails_closed(routes, error):
    gh = ri.StrictGitHub("fake-for-tests", urlopen=github_answers({REPO: (200, {}), **routes}))
    with pytest.raises(error):
        gh.hold("MathAgents", "bob", "bob-old")
