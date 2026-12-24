"""`workshop/admin/regenerate_bots.py` (#1489; BOOTSTRAP §13.3 step 6, §17 step 7) against
`MemberRealm`, through the script's own `ZulipAdmin`: every bot the provisioner owns gets a new
key, the admin bots aside, recognised by the e-mails of the secrets' zuliprc files; no roster,
and no name decides which bot gets one; nothing deactivated, deleted or unsubscribed; no key
printed."""

from __future__ import annotations

import httpx
import pytest
import regenerate_bots
from zulip_provision import ZulipAdmin, ZulipAdminError

from .member_realm import ADMIN, MODERATOR, NOBODY, MemberRealm

SITE = "https://org.zulipchat.com"
PROVISIONER, ORGANIZER = 150, 160
KEY_P = "P" * 32  # the provisioner's new key
OLD = "O" * 32  # every bot's key before the pass, which the old server could read
#: (user ID, full name, e-mail, owner, bot_type, active): one of each kind of #1489's table
BOTS = [
    (900, "Workshop admin", "workshop-admin-bot@org", PROVISIONER, 1, True),  # E
    (901, "Workshop admin · ws1", "ws1-admin-bot@org", PROVISIONER, 1, True),  # E
    (301, "Codex · alice", "codex-alice-bot@org", PROVISIONER, 1, True),  # A: a row's
    (302, "Claude · alice", "claude-alice-bot@org", PROVISIONER, 1, True),  # A
    (303, "Codex · bob", "codex-bob-bot@org", PROVISIONER, 1, True),  # B: a refused row's
    (304, "Claude · carol", "claude-carol-bot@org", PROVISIONER, 1, True),  # D: no row
    (305, "Codex · dave", "codex-dave-bot@org", PROVISIONER, 1, False),  # C: deactivated
    (306, "Helper", "helper-bot@org", PROVISIONER, 1, True),  # F: a name zab never gives
    (307, "Codex · erin", "codex-erin-bot@org", PROVISIONER, 3, True),  # F: another type
    (308, "Claude · gus", "claude-gus-bot@org", PROVISIONER, None, True),  # F: type not given
    (309, "Codex · frank", "codex-frank-bot@org", ORGANIZER, 1, True),  # G: another owner's
    (310, "Workshop admin · ws2", "ws2-admin-bot@org", PROVISIONER, 1, True),  # E, missed
]
LEFT = {900, 901}
UNTOUCHED = {305, 309}  # not in the provisioner's `GET /bots`
REGENERATED = {uid for uid, *_ in BOTS} - LEFT - UNTOUCHED


def zuliprc(path, email: str, key: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"[api]\nemail={email}\nkey={key}\nsite={SITE}\n")
    return str(path)


@pytest.fixture
def realm() -> MemberRealm:
    realm = MemberRealm()
    realm.human(PROVISIONER, "zab-provisioner", "prov@example.org", role=MODERATOR, api_key=KEY_P)
    realm.human(ORGANIZER, "Olga", "olga@example.org", role=ADMIN)
    for uid, name, email, owner, kind, active in BOTS:
        extra = {} if kind is None else {"bot_type": kind}
        realm.bot(uid, name, email, owner, api_key=OLD, **extra)
        realm.users[uid]["is_active"] = active
    return realm


@pytest.fixture
def secrets(tmp_path):
    """The secrets of the server being rebuilt: step 3's admin bots' zuliprc files, and one of a
    bot the provisioner doesn't list (another owner's, a stale file)."""
    root = tmp_path / "secrets"
    zuliprc(root / "provisioner.zuliprc", "prov@example.org", KEY_P)
    zuliprc(root / "global.zuliprc", "workshop-admin-bot@org", "G" * 32)
    zuliprc(root / "bots" / "ws1.zuliprc", "ws1-admin-bot@org", "W" * 32)
    zuliprc(root / "bots" / "ws3.zuliprc", "ws3-admin-bot@org", "X" * 32)
    return root


def run(realm, secrets, *more, transport=None):
    argv = ["--zuliprc", str(secrets / "provisioner.zuliprc"), "--admin-secrets", str(secrets)]
    return regenerate_bots.main([*argv, *more], transport=transport or realm.transport())


def works(realm, email: str, key: str) -> bool:
    admin = ZulipAdmin(SITE, email, key, transport=realm.transport())
    try:
        return admin.me()["email"] == email
    except ZulipAdminError as exc:
        assert (exc.status, exc.code) == (401, "UNAUTHORIZED")
        return False


def label(uid: int) -> str:
    _, name, email, *_ = next(b for b in BOTS if b[0] == uid)
    return f"{name} <{email}>"


def test_the_dry_run_says_what_it_would_do_and_asks_nothing_but_gets(realm, secrets, capsys):
    """The dry run's lines, bot by bot, then the bots to look at, the warning of an admin bot
    the files miss, the note of a file whose bot isn't listed, and the count; GETs only."""
    assert run(realm, secrets, "--dry-run") == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == f"as zab-provisioner ({PROVISIONER})"
    assert f"left: admin bot {label(900)} (global.zuliprc)" in out
    assert f"left: admin bot {label(901)} (bots/ws1.zuliprc)" in out
    assert {line for line in out if line.startswith("would regenerate: ")} == {
        f"would regenerate: {label(uid)}" for uid in REGENERATED
    }
    assert f"look at: {label(306)}: its name is after no slug and no admin bot" in out
    assert (
        f"look at: {label(307)}: bot_type 3, not a generic bot (1), the only kind zab makes"
    ) in out
    assert f"look at: {label(308)}: neither GET /bots nor GET /users gives its type" in out
    assert sum(line.startswith("look at: ") for line in out) == 3
    warning = [line for line in out if line.startswith("WARNING: ")]
    assert warning == [
        f"WARNING: {label(310)} is named like an admin bot, but no zuliprc under {secrets} holds "
        "its e-mail: a run gives it a key nobody saves; if it is one, save its zuliprc there first"
    ]
    assert (
        "note: bots/ws3.zuliprc's bot <ws3-admin-bot@org> is not among the provisioner's active "
        "bots: left as it is"
    ) in out
    assert (
        out[-1]
        == f"would regenerate {len(REGENERATED)} of {len(REGENERATED)} bots; left 2 admin bots"
    )
    assert {method for _, method, _ in realm.requests} == {"GET"}
    assert all(realm.users[uid]["api_key"] == OLD for uid, *_ in BOTS)


def test_a_run_gives_every_bot_a_new_key_but_the_admin_bots(realm, secrets, capsys):
    """Each bot `GET /bots` lists, the admin bots aside, gets a new key, and its old one, which
    the old server could read, stops working; the admin bots, a deactivated bot and another
    owner's keep theirs. Only regenerations are asked for: nothing deactivated, deleted or
    subscribed. No key is printed."""
    assert run(realm, secrets) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert {line for line in lines if line.startswith("regenerated: ")} == {
        f"regenerated: {label(uid)}" for uid in REGENERATED
    }
    assert (
        lines[-1] == f"regenerated {len(REGENERATED)} of {len(REGENERATED)} bots; left 2 admin bots"
    )
    assert (
        "its new key is saved nowhere; if it is one, regenerate it again and save it there" in out
    )
    for uid, _, email, *_ in BOTS:
        new = realm.users[uid]["api_key"] != OLD
        assert new is (uid in REGENERATED), uid
        assert works(realm, email, OLD) is (uid not in REGENERATED and uid != 305), uid
        if new:
            assert works(realm, email, realm.users[uid]["api_key"])
            assert realm.users[uid]["api_key"] not in out
    assert OLD not in out and KEY_P not in out
    changes = sorted(path for _, method, path in realm.requests if method != "GET")
    assert changes == sorted(f"bots/{uid}/api_key/regenerate" for uid in REGENERATED)
    assert realm.users[305]["is_active"] is False  # C: still deactivated, its key unchanged


def test_a_failure_partway_is_said_and_a_second_run_is_safe(realm, secrets, capsys):
    """A regeneration whose answer never comes (a transport error, after which the key may or
    may not be new) is a `FAILED:` line; the other bots go on, the count says to run it again,
    and the exit is 1. A second run gives every bot a new key again, the failed one included,
    and exits 0: no key was kept, so nothing it made the first time is lost."""

    def flaky(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/bots/303/api_key/regenerate"):
            raise httpx.ReadTimeout("no answer", request=request)
        return realm.handler(request)

    assert run(realm, secrets, transport=httpx.MockTransport(flaky)) == 1
    out = capsys.readouterr().out.splitlines()
    assert f"FAILED: {label(303)}: no answer" in out
    assert f"regenerated: {label(304)}" in out  # the bots after it went on
    n = len(REGENERATED)
    assert out[-1] == f"regenerated {n - 1} of {n} bots; left 2 admin bots; 1 FAILED: run it again"
    first = {uid: realm.users[uid]["api_key"] for uid in REGENERATED}
    assert run(realm, secrets) == 0
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"regenerated {n} of {n} bots; left 2 admin bots"
    )
    assert all(realm.users[uid]["api_key"] not in (OLD, first[uid]) for uid in REGENERATED)


def test_a_bot_the_listing_leaves_out_is_found_by_its_e_mail_or_fails(realm, secrets, capsys):
    """`GET /users` can leave out a bot (#396): its ID then comes from `GET /users/{its e-mail}`,
    as provisioning finds it (`_resolve_bot_id`). One that lookup doesn't find either is a
    `FAILED:` line, its key unchanged, and the exit is 1."""
    realm.unlisted |= {301, 302}
    realm.users[302]["visibility"] = NOBODY  # its address found by no one: no ID
    assert run(realm, secrets) == 1
    out = capsys.readouterr().out.splitlines()
    assert f"regenerated: {label(301)}" in out and realm.users[301]["api_key"] != OLD
    why = "Zulip NO_USER_ID (HTTP 0): Claude · alice is not in the users listing"
    assert f"FAILED: {label(302)}: {why}" in out
    assert realm.users[302]["api_key"] == OLD


@pytest.mark.parametrize("files", ["none", "unreadable"])
def test_without_the_admin_bots_files_it_refuses_and_asks_nothing(realm, tmp_path, files, capsys):
    """No `global.zuliprc` and no `bots/*.zuliprc`, or one that isn't a zuliprc: refused with
    exit 2 before any request, since every admin bot not recognised would get a key nobody
    saved."""
    secrets = tmp_path / "secrets"
    zuliprc(secrets / "provisioner.zuliprc", "prov@example.org", KEY_P)
    if files == "unreadable":
        zuliprc(secrets / "global.zuliprc", "workshop-admin-bot@org", "G" * 32)
        (secrets / "bots").mkdir()
        (secrets / "bots" / "ws1.zuliprc").write_text("not a zuliprc\n")
    assert run(realm, secrets) == 2
    err = capsys.readouterr().err
    assert err.startswith("regenerate_bots.py: refused, nothing asked of Zulip: ")
    assert ("no admin bot to leave" in err) is (files == "none")
    assert realm.requests == []


def test_an_admin_bot_is_known_by_its_e_mail_not_its_name(realm, secrets, capsys):
    """A renamed admin bot is left all the same; a bot that takes an admin bot's name, without
    its e-mail in the files, is regenerated, and warned of."""
    realm.users[901]["full_name"] = "Codex · renamed"
    assert run(realm, secrets) == 1  # left, warned of, and the pass hasn't ended (#1489)
    out = capsys.readouterr().out.splitlines()
    assert "left: admin bot Codex · renamed <ws1-admin-bot@org> (bots/ws1.zuliprc)" in out
    assert realm.users[901]["api_key"] == OLD and realm.users[310]["api_key"] != OLD
    assert any(line.startswith(f"WARNING: {label(310)} is named like an admin bot") for line in out)
    realm.users[901]["full_name"] = "Workshop admin · ws1"  # given back its name: it ends
    assert run(realm, secrets) == 0


@pytest.mark.parametrize("dry", [True, False])
def test_a_file_that_names_a_participants_bot_leaves_it_and_says_so(realm, secrets, capsys, dry):
    """The review's N1 on #1507: a secrets file that holds a participant bot's e-mail, by mistake,
    makes the pass leave that bot, recognised by e-mail as ever, its old key still working. A
    left bot that isn't named like an admin bot is warned of, in the dry run and in the run."""
    zuliprc(secrets / "bots" / "ws1.zuliprc", "codex-alice-bot@org", "W" * 32)
    assert run(realm, secrets, *(["--dry-run"] if dry else [])) == 1  # it hasn't ended
    out = capsys.readouterr().out.splitlines()
    assert f"left: admin bot {label(301)} (bots/ws1.zuliprc)" in out
    tail = (
        "a run leaves it the key the server could read; put that admin bot's own zuliprc there "
        "first"
        if dry
        else "it keeps the key the server could read; put that admin bot's own zuliprc there, "
        "and run it again"
    )
    assert (
        f"WARNING: {label(301)} {'is' if dry else 'was'} left as the admin bot of "
        f"bots/ws1.zuliprc, but isn't named like one: if it is one, give it back its name; if "
        f"it isn't, {tail}. The pass exits 1 until then"
    ) in out
    assert works(realm, "codex-alice-bot@org", OLD)  # left: the file's mistake keeps it working
    # the admin bot that file should have named is warned of too, by its name
    assert any(line.startswith(f"WARNING: {label(901)} is named like an admin bot") for line in out)
    assert not any("left as the admin bot" in line and label(900) in line for line in out)
    zuliprc(secrets / "bots" / "ws1.zuliprc", "ws1-admin-bot@org", "W" * 32)  # put right
    assert run(realm, secrets) == 0
    assert not works(realm, "codex-alice-bot@org", OLD)  # regenerated now


@pytest.mark.parametrize("upper", ["the file", "the listing"])
def test_an_admin_bots_e_mail_is_matched_whatever_its_case(realm, secrets, capsys, upper):
    """The review's N2 on #1507: an admin bot is recognised by its e-mail whatever the case on
    either side, its file's or `GET /bots`'s, as e-mail addresses are compared everywhere here
    (`_user_email`)."""
    if upper == "the file":
        zuliprc(secrets / "bots" / "ws1.zuliprc", "WS1-Admin-Bot@org", "W" * 32)
    else:
        realm.users[901]["email"] = "WS1-Admin-Bot@org"
    assert run(realm, secrets) == 0
    out = capsys.readouterr().out.splitlines()
    assert any(line.startswith("left: admin bot Workshop admin · ws1 <") for line in out), out
    assert realm.users[901]["api_key"] == OLD


def test_an_answer_without_a_key_is_a_failure_not_a_regeneration(realm, secrets, capsys, caplog):
    """Codex 7644676559 on #1507: a regeneration counts only when Zulip's answer holds a
    non-empty `api_key`; a 2xx answer of `{}` (a proxy, a truncated body) is no sign that the key
    the old server could read was replaced. That bot is a `FAILED:` line in the form of the
    others, the other bots are regenerated, and the run exits 1. Nothing of any answer reaches
    the output or the log: the keys are tested to be there and dropped."""

    def keyless(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/bots/303/api_key/regenerate"):
            return httpx.Response(200, json={})
        return realm.handler(request)

    assert run(realm, secrets, transport=httpx.MockTransport(keyless)) == 1
    out, err = capsys.readouterr()
    lines = out.splitlines()
    assert (
        f"FAILED: {label(303)}: Zulip NO_API_KEY (HTTP 0): Zulip's answer holds no new key" in lines
    )
    assert realm.users[303]["api_key"] == OLD  # the stand-in never regenerated it
    for uid in REGENERATED - {303}:
        assert f"regenerated: {label(uid)}" in lines, uid
        assert realm.users[uid]["api_key"] != OLD, uid
    n = len(REGENERATED)
    assert (
        lines[-1] == f"regenerated {n - 1} of {n} bots; left 2 admin bots; 1 FAILED: run it again"
    )
    shown = out + err + caplog.text
    assert not [uid for uid in REGENERATED if realm.users[uid]["api_key"] in shown]
    assert OLD not in shown and KEY_P not in shown


def test_an_admin_named_bot_whose_regeneration_is_refused_has_its_key_unknown(
    realm, secrets, capsys
):
    """Line 8 of #1489: the run's warning for a bot named like an admin bot that no secrets file
    names says, after that bot's `FAILED:` line, that its key is unknown, new or not, never that
    its new key is saved nowhere: Zulip refused the regeneration, so it is still the old one."""

    def refused(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path.endswith("/bots/310/api_key/regenerate"):
            return realm.error(400, "BAD_REQUEST", "Insufficient permission")
        return realm.handler(request)

    assert run(realm, secrets, transport=httpx.MockTransport(refused)) == 1
    out = capsys.readouterr().out.splitlines()
    assert f"FAILED: {label(310)}: Zulip BAD_REQUEST (HTTP 400): Insufficient permission" in out
    assert (
        f"WARNING: {label(310)} is named like an admin bot, but no zuliprc under {secrets} holds "
        "its e-mail: its key is unknown, new or not, after its FAILED: line; if it is one, "
        "regenerate it again and save it there"
    ) in out
    assert not any("saved nowhere" in line for line in out)
    assert realm.users[310]["api_key"] == OLD
