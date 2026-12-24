"""`workshop/admin/check_keys.py` (#1489; BOOTSTRAP §17 step 7) against `MemberRealm` and a
stand-in for SSH: which rows of every workshop hold a key that isn't the one Zulip gives now, in
`out/`, at the waker and on the VM."""

from __future__ import annotations

import hashlib
import pathlib
import re
import shutil
import subprocess

import check_keys
import pytest
from admin_common import RunResult
from zulip_provision import ZulipAdmin

from zab.admin.config import Roots

from .member_realm import MODERATOR, MemberRealm
from .test_ending_scripts import SCOPE, WORKSHOP

SITE = "https://org.zulipchat.com"
OLD, NEW, KEY_P = "O" * 32, "N" * 32, "P" * 32
VM = {"alice": "192.0.2.1", "bob": "192.0.2.2", "erin": "192.0.2.5"}
KINDS = ("claude", "codex")
#: `sha256sum`'s line for `/dev/null`, the last of a whole answer
WHOLE = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  /dev/null"


def rc(slug: str, kind: str, key: str) -> str:
    return f"[api]\nemail={kind}-{slug}-bot@org\nkey={key}\nsite={SITE}\n"


def digest(kind: str, text: str) -> str:
    """`sha256sum`'s line for the VM's file."""
    return f"{hashlib.sha256(text.encode()).hexdigest()}  /home/agent/.config/zab/{kind}.zuliprc"


class Server:
    """Two workshops, harvard-2026 (alice, bob, and carol, who has no VM and no bots) and
    zab-test (erin), after a whole recovery: every copy is the current key. `vms`: each VM's two
    files by address, or a RunResult; `asked`: the SSH command lines."""

    def __init__(self, tmp: pathlib.Path) -> None:
        self.tmp, self.asked = tmp, list[list[str]]()
        ws, etc = tmp / "ws", tmp / "etc"
        text = 'provider = "aws"\nadmins = [101]\ndeployers = [101]\ndestructive_approvals = 2\n'
        text += f'[global]\nscope = "{SCOPE}"\nregions = ["us-west-2"]\n'
        text += 'instance_types = ["m7a.2xlarge"]\n'
        waker = ""
        self.realm = MemberRealm()
        self.realm.human(150, "zab-provisioner", "prov@org", role=MODERATOR, api_key=KEY_P)
        self.vms: dict[str, dict[str, str] | RunResult] = {}
        for n, (name, slugs) in enumerate(
            (("harvard-2026", ("alice", "bob", "carol")), ("zab-test", ("erin",)))
        ):
            text += WORKSHOP.format(
                name=name, ws=ws, etc=etc, organizer=103 + n, bot=901 + n, channel=42 + n
            )
            (ws / name / "out").mkdir(parents=True)
            rows = "".join(f"{s},{s}@example.org,{VM.get(s, '')}\n" for s in slugs)
            (ws / name / "roster.csv").write_text("slug,email,ip\n" + rows)
            waker += f'[[workshop]]\nname = "{name}"\n'
            for slug in (s for s in slugs if s in VM):
                self.vms[VM[slug]] = {}
                for kind in KINDS:
                    uid = 300 + len(self.realm.users)
                    email = f"{kind}-{slug}-bot@org"
                    self.realm.bot(uid, f"{kind} · {slug}", email, 150, api_key=NEW)
                    copy = tmp / "waker" / name / slug / f"{kind}.zuliprc"
                    waker += f'[[workshop.bots]]\nname = "{kind}-{slug}"\nzuliprc = "{copy}"\n'
                    for path in (copy, self.out(slug, kind)):
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(rc(slug, kind, NEW))
                    self.vms[VM[slug]][kind] = rc(slug, kind, NEW)
        etc.mkdir()
        (etc / "admin.toml").write_text(text)
        (tmp / "waker" / "config.toml").write_text(waker)
        self.roots = Roots(str(ws), str(etc / "secrets"), str(etc / "break-glass"))

    def out(self, slug: str, kind: str) -> pathlib.Path:
        name = "zab-test" if slug == "erin" else "harvard-2026"
        return self.tmp / "ws" / name / "out" / slug / f"{kind}.zuliprc"

    def ssh(self, argv, *, timeout_s=120.0, env=None, stdin=None) -> RunResult:
        self.asked.append(argv)
        vm = self.vms[argv[argv.index("--") - 1].removeprefix("ubuntu@")]
        if isinstance(vm, RunResult):
            return vm
        lines = [digest(kind, text) for kind, text in vm.items()]
        return RunResult(0 if len(vm) == 2 else 1, "\n".join([*lines, WHOLE]) + "\n", "")

    def run(self, *more: str) -> int:
        admin = ZulipAdmin(SITE, "prov@org", KEY_P, transport=self.realm.transport())
        argv = ["--config", str(self.tmp / "etc/admin.toml"), "--parallel", "1"]
        argv += ["--waker-dir", str(self.tmp / "waker"), *more]
        return check_keys.main(argv, admin=admin, runner=self.ssh, roots=self.roots)


@pytest.fixture
def server(tmp_path) -> Server:
    return Server(tmp_path)


def line(out: str, slug: str) -> list[str]:
    """The cells of `slug`'s line of the table."""
    (found,) = [x for x in out.splitlines() if re.match(rf"\S+ +{slug} ", x)]
    return re.split(r" {2,}", found.strip())


def test_every_copy_current_is_exit_0_after_one_request(server, capsys):
    """One `GET /bots` with the provisioner's key, and no other key sent; carol, who holds
    nothing, isn't counted; a read-only command on each VM; no key and no address printed."""
    assert server.run() == 0
    out = capsys.readouterr().out
    assert out == (
        "harvard-2026: the waker is on for 2 of 2 rows with a VM\n"
        "zab-test: the waker is on for 1 of 1 rows with a VM\n"
        "3 of 3 rows hold only current keys\n"
    )
    assert server.realm.requests == [("prov@org", "GET", "bots")]
    assert len(server.asked) == 3
    for argv in server.asked:
        assert argv[-1] == check_keys.DIGESTS_CMD and "sudo -u agent sha256sum" in argv[-1]
        assert any("harvard-2026/out/known_hosts" in a or "zab-test/out/known_hosts" in a
                   for a in argv)  # fmt: skip


@pytest.mark.parametrize(
    ("forgotten", "cells"),
    [
        ("nothing done", ["DEAD", "DEAD", "DEAD",
                          "!provision zulip alice; !waker on alice; !rollout <the release it "
                          "runs> alice"]),
        ("waker on", ["current", "DEAD", "current", "!waker on alice"]),
        ("rollout", ["current", "current", "not as out/",
                     "!rollout <the release it runs> alice"]),
        ("one bot", ["codex current, claude DEAD", "current", "codex current, claude DEAD",
                     "!provision zulip alice; !rollout <the release it runs> alice"]),
    ],
)  # fmt: skip
def test_a_step_forgotten_for_a_row_is_named(server, capsys, forgotten, cells):
    """Each of the three plans that wasn't sent since the pass, by the copy it writes."""
    waker = server.tmp / "waker/harvard-2026/alice"
    for kind in KINDS if forgotten != "one bot" else ("claude",):
        old = rc("alice", kind, OLD)
        if forgotten in ("nothing done", "one bot"):
            server.out("alice", kind).write_text(old)
        if forgotten in ("nothing done", "waker on"):
            (waker / f"{kind}.zuliprc").write_text(old)
        if forgotten != "waker on":
            server.vms[VM["alice"]][kind] = old
    assert server.run() == 1
    out = capsys.readouterr().out
    assert line(out, "alice") == ["harvard-2026", "alice", *cells]
    assert "2 of 3 rows hold only current keys" in out and "bob  " not in out
    assert OLD not in out and NEW not in out and KEY_P not in out
    assert ("!provision zulip hold <slug>" in out) == ("!provision zulip" in cells[-1])


def test_what_it_cant_see_is_said_and_never_counted_as_current(server, capsys):
    """A stopped VM; a VM with one file gone; a bot no longer the provisioner's active one; a
    malformed file, none of it printed; what a VM prints is never shown."""
    server.vms[VM["alice"]] = RunResult(255, "", f"key={OLD}, the VM's own words\n{NEW}\n")
    server.vms[VM["bob"]] = {"codex": rc("bob", "codex", NEW)}
    (server.tmp / "waker/harvard-2026/bob/codex.zuliprc").write_text(f"key={OLD}\n")
    (server.tmp / "waker/harvard-2026/alice/codex.zuliprc").write_text(rc("alice", "codex", OLD))
    for user in server.realm.users.values():
        user["is_active"] = user["is_active"] and "erin" not in user["email"]
    assert server.run() == 1
    out = capsys.readouterr().out
    # a row with a VM, seen or not, is never told `!waker off` (the review of #1736, N1)
    assert line(out, "alice")[2:] == [
        "current", "codex DEAD, claude current", "not seen",
        "!waker on alice; see below: !start alice if it is stopped; then run this again",
    ]  # fmt: skip
    assert "alice: its VM wasn't seen: ssh couldn't connect, or was cut off" in out
    assert NEW not in out and "own words" not in out
    assert line(out, "bob")[2:5] == [
        "current", "codex unreadable, claude current", "codex current, claude missing",
    ]  # fmt: skip
    assert line(out, "erin")[2:] == [
        *["not listed"] * 3,
        "!provision zulip erin; !waker on erin; !rollout <the release it runs> erin",
    ]
    assert "0 of 3 rows" in out and OLD not in out
    junk = f"alice: all current\n{'0' * 64}  /etc/passwd\n{WHOLE}\n"
    server.vms[VM["bob"]] = RunResult(0, junk, "")
    assert server.run() == 1 and "all current" not in (out := capsys.readouterr().out)
    assert line(out, "bob")[4] == "missing"


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        (RunResult(255, digest("codex", rc("alice", "codex", NEW)) + "\n", ""),
         "ssh couldn't connect, or was cut off"),
        (RunResult(1, "", "sudo: a password is required\n"),
         "its files' read as `agent` failed there"),
        (RunResult(-1, "", "timed out after 60 s: ssh"), "no answer in time"),
    ],
    ids=["cut off after one file", "sudo refused", "timed out"],
)  # fmt: skip
def test_a_vms_answer_that_isnt_whole_is_not_seen(server, capsys, answer, why):
    """#1489, items 5, 6 and 10 of 7999956037: neither file is said to be missing, for which a
    `!rollout` would be sent; and what to send doesn't take the VM for a stopped one."""
    server.vms[VM["alice"]] = answer
    assert server.run() == 1
    out = capsys.readouterr().out
    assert line(out, "alice")[4:] == [
        "not seen", "see below: !start alice if it is stopped; then run this again",
    ]  # fmt: skip
    assert f"alice: its VM wasn't seen: {why}\n" in out and "sudo:" not in out


@pytest.mark.skipif(not shutil.which("sha256sum"), reason="needs sha256sum, as the VMs have it")
def test_the_vms_command_says_that_its_answer_is_whole(tmp_path):
    """The command itself, but for its `sudo`, on `tmp_path` in place of `agent`'s directory,
    whose files no test reads: `sha256sum` goes on after a missing file, and ends with the line
    that `on_vm` looks for."""
    (tmp_path / "claude.zuliprc").write_text(rc("alice", "claude", NEW))
    command = check_keys.DIGESTS_CMD.partition("sudo -u agent ")[2]
    argv = [a.replace("/home/agent/.config/zab", str(tmp_path)) for a in command.split()]
    assert not any("/home/agent" in a for a in argv)
    done = subprocess.run(argv, capture_output=True, text=True, check=False)  # noqa: S603
    one = digest("claude", rc("alice", "claude", NEW)).replace("/home/agent/.config/zab",
                                                               str(tmp_path))  # fmt: skip
    assert (done.returncode, done.stdout.splitlines()) == (1, [one, WHOLE])
    assert check_keys.WHOLE == WHOLE


@pytest.mark.parametrize(
    ("active", "waker", "cells"),
    [
        (False, True, ["not listed", "not listed", "no VM", "!waker off carol"]),
        (True, True, ["DEAD", "DEAD", "no VM", "!provision zulip carol; !waker off carol"]),
        (True, False, ["DEAD", "off", "no VM", "!provision zulip carol"]),
    ],
    ids=["ended, its waker left on", "torn down, its waker left on", "torn down"],
)
def test_a_row_without_a_vm_is_never_told_to_turn_its_waker_on(
    server, capsys, active, waker, cells
):
    """#1489, items 4 and 10 of 7999956037: `!waker on` is refused for such a row, and a
    `!provision zulip` of an ended one would make it new bots."""
    config = server.tmp / "waker/config.toml"
    mine = ""
    server.out("carol", "codex").parent.mkdir()
    for n, kind in enumerate(KINDS):
        path = server.out("carol", kind)
        path.write_text(rc("carol", kind, OLD))
        server.realm.bot(500 + n, f"{kind} · carol", f"{kind}-carol-bot@org", 150, api_key=NEW)
        server.realm.users[500 + n]["is_active"] = active
        mine += f'[[workshop.bots]]\nname = "{kind}-carol"\nzuliprc = "{path}"\n'
    if waker:
        second = '[[workshop]]\nname = "zab-test"\n'
        config.write_text(config.read_text().replace(second, mine + second))
    assert server.run() == 1
    assert line(capsys.readouterr().out, "carol")[2:] == cells


def test_a_rebuilt_servers_waker_is_named_as_off(server, capsys):
    """The backups don't hold the waker's opt-ins: a waker that is on for nobody isn't an
    error of a row's, but its line names the rows. A workshop without a roster is said."""
    (server.tmp / "waker" / "config.toml").unlink()
    (server.tmp / "ws/zab-test/roster.csv").unlink()
    assert server.run() == 0
    out = capsys.readouterr().out
    assert "harvard-2026: the waker is on for 0 of 2 rows with a VM; off for alice, bob" in out
    assert "zab-test: no roster yet" in out


def test_what_it_cant_read_at_all_is_exit_2(server, capsys):
    """The provisioner's key refused, the waker's config or a roster that doesn't parse: no
    count that could be taken for a result."""
    server.realm.users[150]["api_key"] = NEW
    assert server.run() == 2 and "HTTP 401" in capsys.readouterr().err
    server.realm.users[150]["api_key"] = KEY_P
    erin = '[[workshop.bots]]\nname = "codex-erin"\nzuliprc = "/x"\n'
    twice = "slug,email\nerin,e@example.org\nerin,e@example.org\n"
    waker = "waker/config.toml"
    for path, bad in ((waker, "[["), (waker, 'workshop = "x"'), (waker, "workshop = {}"),
                      (waker, '[[workshop]]\nname = "zab-test"\nbots = {}'),
                      (waker, '[[workshop]]\nname = "zab-test"\nbots = ["x"]'),
                      (waker, '[[workshop]]\nname = "zab-test"\n[[workshop.bots]]\nname = "x"'),
                      # items 2 and 3 of 7999956037: the waker refuses each of these too
                      (waker, "[[workshop]]\n" + erin), (waker, "[[workshop]]\nname = 5\n" + erin),
                      (waker, '[[workshop]]\nname = "Zab-Test"\n' + erin),
                      (waker, '[[workshop]]\nname = "zab-test"\n' + erin + erin),
                      (waker, '[[workshop]]\nname = "zab-test"\n' + erin
                       + '[[workshop]]\nname = "harvard-2026"\n' + erin),
                      ("ws/zab-test/roster.csv", twice), ("etc/admin.toml", "[[")):  # fmt: skip
        held = (server.tmp / path).read_text()
        (server.tmp / path).write_text(bad)
        assert server.run() == 2, path
        out = capsys.readouterr()
        assert out.err.startswith("can't check: ") and "rows hold" not in out.out, path
        (server.tmp / path).write_text(held)


@pytest.mark.parametrize("path", ["waker/config.toml", "ws/zab-test/roster.csv", "ws/zab-test/out"])
def test_a_path_that_cant_be_read_is_never_taken_for_a_missing_one(server, capsys, path):
    """Codex round 1 on #1670: a symbolic-link loop, which `Path.exists` reads as nothing there:
    not a waker that is off, a workshop without a roster, or a row without keys. An `out/` that
    can't be read is that alone (item 1 of 7999956037): frank, who has no VM and no waker entry,
    is told of neither, and erin's waker counts as on."""
    with (server.tmp / "ws/zab-test/roster.csv").open("a") as roster:
        roster.write("frank,frank@example.org,\n")
    held = server.tmp / path
    held.rename(held.with_name("held"))
    held.symlink_to(held.name)
    code, out = server.run(), capsys.readouterr()
    if path.endswith("out"):
        assert code == 1 and line(out.out, "erin")[2:4] == ["unreadable", "current"]
        assert line(out.out, "frank")[2:] == [
            "unreadable", "off", "no VM", "!provision zulip frank",
        ]  # fmt: skip
        assert "zab-test: the waker is on for 1 of 1 rows with a VM\n" in out.out
    else:
        assert code == 2 and out.err.startswith("can't check: OSError")
        assert "rows hold" not in out.out


def test_a_legacy_directory_that_cant_be_read_is_never_taken_for_a_missing_one(server, capsys):
    """#1489, item 10 of 7999956037: carol's keys may be in `out/Carol/`, named after her login,
    which is a symbolic-link loop: she isn't left out as a row that has none."""
    ws = server.tmp / "ws/harvard-2026"
    (ws / "roster.csv").write_text("slug,github,email\ncarol,Carol,carol@example.org\n")
    (ws / "out/Carol").symlink_to("Carol")
    assert server.run() == 1
    assert line(capsys.readouterr().out, "carol")[2:5] == ["unreadable", "off", "no VM"]
