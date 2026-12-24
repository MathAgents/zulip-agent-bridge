"""`workshop/admin/scan_hosts.py` (workshop/admin/README.md §0): record and pin the VMs' host
keys."""

from __future__ import annotations

import shlex
import subprocess

import admin_common as ac
import pytest
import scan_hosts as sh

ROSTER = """github,first_name,last_name,email,repo,github_id,host,ip,zulip_user_id,notes
alice,Alice,Smith,alice@example.org,alice/thesis,1,ws-alice,203.0.113.5,101,
bob,Bob,Jones,bob@example.org,sandbox,2,ws-bob,203.0.113.6,102,
carol,Carol,Lee,carol@example.org,carol/x,3,ws-carol,,103,
"""
# A real ed25519 public key and the fingerprint `ssh-keygen -lf` prints for it.
KEY_A = "AAAAC3NzaC1lZDI1NTE5AAAAIIw1k/2uq+sR/xmp2rpvzxiv4aHSdMJQPSmgtlFJv958"
FP_A = "SHA256:tvhLNl4yO00Wj4H1lib8AsdIejwHRJSNthLmCqy6NlU"
KEY_B = "AAAAC3NzaC1lZDI1NTE5AAAAIKCMJVOcFbqMFsn/rqi0Xz4db4Uxor8qO33BGCEfpXVq"


class FakeKeyscan:
    def __init__(self, keys: dict[str, str]):
        self.keys = keys
        self.calls: list[list[str]] = []

    def __call__(self, argv, *, timeout_s=120.0, env=None, stdin=None):
        self.calls.append(list(argv))
        ip = argv[-1]
        if ip not in self.keys:
            return ac.RunResult(1, "", f"getaddrinfo {ip}: Name or service not known")
        out = f"# {ip}:22 SSH-2.0-OpenSSH_9.6p1\n{ip} ssh-ed25519 {self.keys[ip]}\n"
        return ac.RunResult(0, out, f"# {ip}:22 SSH-2.0-OpenSSH_9.6p1\n")


def test_host_key_fingerprint_matches_ssh_keygen():
    assert ac.host_key_fingerprint(f"203.0.113.5 ssh-ed25519 {KEY_A}") == FP_A
    with pytest.raises(ValueError):
        ac.host_key_fingerprint("203.0.113.5 ssh-ed25519")
    with pytest.raises(ValueError):
        ac.host_key_fingerprint("203.0.113.5 ssh-ed25519 ???")


def test_scan_records_prints_fingerprints_and_refuses_changed_keys(tmp_path, monkeypatch, capsys):
    roster = tmp_path / "roster.csv"
    roster.write_text(ROSTER)
    kh = tmp_path / "out" / "known_hosts"
    keyscan = FakeKeyscan({"203.0.113.5": KEY_A, "203.0.113.6": KEY_B})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    code = sh.main(["--roster", str(roster), "--known-hosts", str(kh)])
    assert code == 1  # carol has no ip yet
    out = capsys.readouterr()
    assert FP_A in out.out and "added" in out.out and "no IP address for 'carol'" in out.out
    assert "2 key(s) written" in out.out and "0 matched the console" in out.out
    # no host_keys in this roster: recorded, with a warning to compare by hand
    assert "not verified (no host_keys in the roster): alice, bob" in out.err
    assert "get-console-output --latest" in out.err
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n203.0.113.6 ssh-ed25519 {KEY_B}\n"
    assert all(c[:5] == ["ssh-keyscan", "-T", "10", "-t", "ed25519"] for c in keyscan.calls)
    # a second run changes nothing
    code = sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--only", "alice"])
    assert code == 0 and "unchanged" in capsys.readouterr().out
    # a changed key is refused and the file keeps the recorded one
    keyscan.keys["203.0.113.5"] = KEY_B
    code = sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--only", "alice"])
    out = capsys.readouterr()
    assert code == 1 and "CHANGED" in out.out and f"recorded {FP_A}" in out.out
    assert "1 host(s) need attention" in out.err
    assert f"203.0.113.5 ssh-ed25519 {KEY_A}\n" in kh.read_text()
    # --replace accepts it and says what it replaced
    code = sh.main(
        ["--roster", str(roster), "--known-hosts", str(kh), "--only", "alice", "--replace"]
    )
    out = capsys.readouterr().out
    assert code == 0 and "replaced" in out and f"was {FP_A}" in out
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_B}\n203.0.113.6 ssh-ed25519 {KEY_B}\n"
    # an unreachable VM is a row, not a crash, and the file is untouched
    keyscan.keys.pop("203.0.113.6")
    before = kh.read_text()
    code = sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--only", "bob"])
    assert code == 1 and "unreachable" in capsys.readouterr().out and kh.read_text() == before


def test_a_scan_writes_its_pins_into_the_file_as_it_is_under_the_lock(
    tmp_path, monkeypatch, capsys
):
    """Codex round 4 on #1322, the review's N3: a plain scan reads the pins before its scans,
    and writes only its own, into the file as it reads it again under the lock: a pin another
    run changed meanwhile (bob's, by a `--replace` of its own) stays as that run wrote it, never
    as this run had read it."""
    roster = tmp_path / "roster.csv"
    roster.write_text(ROSTER)
    kh = tmp_path / "out" / "known_hosts"
    kh.parent.mkdir()
    kh.write_text(f"203.0.113.6 ssh-ed25519 {KEY_A}\n")  # bob's, as this run reads it
    keyscan = FakeKeyscan({"203.0.113.5": KEY_A})

    def meanwhile(argv, **kw):  # another run's pin, written while alice is scanned
        sh.write_known_hosts(kh, {"203.0.113.6": f"203.0.113.6 ssh-ed25519 {KEY_B}"})
        return keyscan(argv, **kw)

    monkeypatch.setattr(sh, "subprocess_runner", meanwhile)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--only", "alice"]) == 0
    assert "1 key(s) written" in capsys.readouterr().out
    assert sh.read_known_hosts(kh) == {
        "203.0.113.6": f"203.0.113.6 ssh-ed25519 {KEY_B}",
        "203.0.113.5": f"203.0.113.5 ssh-ed25519 {KEY_A}",
    }


def test_known_hosts_file_keeps_foreign_lines(tmp_path):
    kh = tmp_path / "known_hosts"
    kh.write_text(
        "# comment\nother.example.org ssh-rsa AAAAB3 extra\n203.0.113.5 ssh-ed25519 OLD\n"
    )
    assert sh.read_known_hosts(kh) == {"203.0.113.5": "203.0.113.5 ssh-ed25519 OLD"}
    sh.write_known_hosts(kh, {"203.0.113.5": f"203.0.113.5 ssh-ed25519 {KEY_A}"})
    assert kh.read_text() == (
        f"# comment\nother.example.org ssh-rsa AAAAB3 extra\n203.0.113.5 ssh-ed25519 {KEY_A}\n"
    )
    assert sh.key_line(
        f"# c\n203.0.113.5 ssh-rsa X\n203.0.113.5 ssh-ed25519 {KEY_A} \n", "203.0.113.5"
    ) == (f"203.0.113.5 ssh-ed25519 {KEY_A}")
    assert sh.key_line("203.0.113.9 ssh-ed25519 X\n", "203.0.113.5") is None


def test_scan_refuses_duplicate_rows(tmp_path, monkeypatch, capsys):
    roster = tmp_path / "roster.csv"
    roster.write_text(ROSTER + "dave,D,K,d@example.org,d/x,4,ws-dave,203.0.113.5,104,\n")
    keyscan = FakeKeyscan({})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(tmp_path / "kh")]) == 1
    err = capsys.readouterr().err
    assert "roster: duplicate ip '203.0.113.5': rows alice and dave" in err and not keyscan.calls
    assert "launch.py --only <the row whose VM has it> (the bot's !launch) clears" in err  # #604


def test_scan_checks_the_key_against_the_console_fingerprints(tmp_path, monkeypatch, capsys):
    """PM on #36 (Mon 07:10): launch.py records the console's fingerprints in `host_keys`, and
    the scanned key must be one of them; a mismatch is refused even with --replace."""
    roster = tmp_path / "roster.csv"
    roster.write_text(
        "slug,email,host,ip,host_keys\n"
        f"alice,alice@example.org,ws-alice,203.0.113.5,SHA256:ecdsa-one {FP_A} SHA256:rsa-one\n"
        "bob,bob@example.org,ws-bob,203.0.113.6,SHA256:someone-else\n"
    )
    kh = tmp_path / "known_hosts"
    keyscan = FakeKeyscan({"203.0.113.5": KEY_A, "203.0.113.6": KEY_B})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    for extra in ([], ["--replace"]):
        code = sh.main(["--roster", str(roster), "--known-hosts", str(kh), *extra])
        out = capsys.readouterr()
        assert code == 1 and "1 matched the console" in out.out and "verified" in out.out
        assert "MISMATCH" in out.out and "SHA256:someone-else" in out.out
        assert "not verified" not in out.err
        assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n"  # bob's key not recorded


def test_a_key_the_console_printed_replaces_a_previous_vms_at_that_address(
    tmp_path, monkeypatch, capsys
):
    """#604: EC2 gave alice's new VM the address of a VM torn down before, whose key known_hosts
    pins. Her row's `host_keys`, from her VM's console, vouch for the new key: it replaces the
    old one, without --replace. A key the console didn't print is still refused (CHANGED)."""
    roster = tmp_path / "roster.csv"
    roster.write_text(
        f"slug,email,host,ip,host_keys\nalice,alice@example.org,ws-alice,203.0.113.5,{FP_A}\n"
        "bob,bob@example.org,ws-bob,203.0.113.6,\n"
    )
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_B}\n203.0.113.6 ssh-ed25519 {KEY_A}\n")
    keyscan = FakeKeyscan({"203.0.113.5": KEY_A, "203.0.113.6": KEY_B})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh)]) == 1  # bob's: CHANGED
    out = capsys.readouterr().out
    assert "the console printed this one: the recorded key was a previous VM's here" in out
    assert "CHANGED" in out and "not replaced (use --replace)" in out
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n203.0.113.6 ssh-ed25519 {KEY_A}\n"


# ------------------------------------------------------------- VMs named by instance (#917)

IID_A, IID_B = "i-0aaaaaaaaaaaaaaaa", "i-0bbbbbbbbbbbbbbbb"


def ec2_vm(iid: str, ip: str, participant: str, *, state: str = "running") -> dict:
    """DescribeInstances' instance; `ip` its Elastic IP, listed on its interface when stopped."""
    return {
        "InstanceId": iid, "State": {"Name": state},
        "PublicIpAddress": ip if state == "running" else None,
        "NetworkInterfaces": [{"Association": {"PublicIp": ip}}],
        "Tags": [{"Key": "participant", "Value": participant}],
    }  # fmt: skip


def lookup_of(monkeypatch, vms: list[dict]) -> list[bool]:
    """`scan_hosts.lookup` reading `vms` as the workshop's; each call's `always`."""
    asked: list[bool] = []

    def lookup(opts, rows, *, always=False):
        asked.append(always)
        return ac.Addresses(lambda: list(vms), "us-west-2")

    monkeypatch.setattr(sh, "lookup", lookup)
    return asked


def test_a_vm_named_by_its_instance_is_scanned_where_ec2_says_and_pinned_under_it(
    tmp_path, monkeypatch, capsys
):
    """#917: alice's row names her VM by its instance; its `ip`, the address it had, is bob's
    VM's now. The scan reaches her VM where EC2 shows it, and records the key under its ID."""
    roster = tmp_path / "roster.csv"
    roster.write_text(
        f"slug,email,host,ip,instance,host_keys\nalice,a@example.org,ws-alice,203.0.113.6,"
        f"{IID_A},{FP_A}\n"
    )
    kh = tmp_path / "known_hosts"
    lookup_of(monkeypatch, [ec2_vm(IID_A, "198.51.100.20", "alice")])
    keyscan = FakeKeyscan({"198.51.100.20": KEY_A, "203.0.113.6": KEY_B})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh)]) == 0
    out = capsys.readouterr().out
    assert "198.51.100.20" in out and "added" in out and "verified" in out
    assert [c[-1] for c in keyscan.calls] == ["198.51.100.20"]
    assert kh.read_text() == f"{IID_A} ssh-ed25519 {KEY_A}\n"
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh)]) == 0
    assert "unchanged" in capsys.readouterr().out
    # another participant's VM under that instance is never scanned (a mistyped `instance`)
    lookup_of(monkeypatch, [ec2_vm(IID_A, "198.51.100.20", "bob")])
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh)]) == 1
    assert "tagged participant=bob, not alice" in capsys.readouterr().out
    assert len(keyscan.calls) == 2


def test_rekey_names_each_vm_by_its_instance_with_the_key_pinned_at_its_address(
    tmp_path, monkeypatch, capsys
):
    """#917's migration, its step 1: alice's VM is at her Elastic IP, stopped, its key pinned
    there; bob's is not pinned yet. Each row gets its VM's instance, and alice's key is recorded
    under it too, nothing scanned. Carol has no VM; dave's address is another participant's VM,
    so his row is left as it was. (A spare at a row's address: the test below.)"""
    roster = tmp_path / "roster.csv"
    roster.write_text(ROSTER + "dave,D,K,d@example.org,d/x,4,ws-dave,203.0.113.7,104,\n")
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")
    vms = [
        ec2_vm(IID_A, "203.0.113.5", "alice", state="stopped"),
        ec2_vm(IID_B, "203.0.113.6", "bob"),
        ec2_vm("i-0cccccccccccccccc", "203.0.113.7", "erin"),
    ]
    asked = lookup_of(monkeypatch, vms)
    keyscan = FakeKeyscan({})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert asked == [True] and not keyscan.calls
    assert f"its key at 203.0.113.5, now under {IID_A}" in out
    assert "no key pinned at its ip: scan it next" in out
    assert "no live VM of the scope at its ip (none)" in out  # carol
    assert "is tagged participant=erin, not dave: nothing changed" in out
    rows = {r["slug"]: r for r in ac.load_roster(str(roster))}
    named = [rows[s]["instance"] for s in ("alice", "bob", "carol", "dave")]
    assert named == [IID_A, IID_B, "", ""]
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n{IID_A} ssh-ed25519 {KEY_A}\n"
    # again: nothing left to move but carol's and dave's
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert f"named by its instance {IID_A}" in capsys.readouterr().out


@pytest.mark.parametrize("pinned", [True, False])
def test_rekey_never_names_a_spare_at_a_rows_address(tmp_path, monkeypatch, capsys, pinned):
    """#1484, item 6 (#1463's item 6; the re-review 7605995462 on #1471): alice's VM is gone, its
    Elastic IP released by hand, and AWS gave that address to zab-spare-1 since; the key pinned
    there is her old VM's. `--rekey` wrote the spare's instance into her row, her old pin under
    it: SSH refused the spare, but the bot took it for her VM from then on. It is refused now,
    nothing written, whether a key is pinned there or not. A spare handed over by hand before
    #917, which `--rekey` can't tell from this, is named as ORGANIZERS §7.2 names one now."""
    roster = tmp_path / "roster.csv"
    text = "slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
    roster.write_text(text)
    kh = tmp_path / "known_hosts"
    pins = f"203.0.113.5 ssh-ed25519 {KEY_A}\n" * pinned
    if pins:
        kh.write_text(pins)
    lookup_of(monkeypatch, [ec2_vm(IID_B, "203.0.113.5", "zab-spare-1")])
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = " ".join(capsys.readouterr().out.split())
    said = f"the VM {IID_B} at its ip is tagged participant=zab-spare-1, a spare, which --rekey"
    assert f"{said} never names" in out and "0 key(s) written" in out, out
    # how to tell a hand-over by hand from a stale ip (the review of #1494, N3)
    assert "its entry in out/spares.json marked adopted_by the row" in out, out
    assert roster.read_text() == text
    assert (kh.read_text() if kh.exists() else "") == pins


def test_rekey_never_takes_an_instance_a_row_names_nor_a_pin_it_has(tmp_path, monkeypatch, capsys):
    """Codex on #1322: bob's address is the VM alice's row names already (a spare she was given
    by hand): his row keeps its address, the roster still reads. Carol's VM has another key
    pinned under its instance than at her address: nothing changes for her either."""
    roster = tmp_path / "roster.csv"
    roster.write_text(
        "slug,email,host,ip,instance\nalice,a@x.org,ws-alice,198.51.100.1,"
        f"{IID_A}\nbob,b@x.org,ws-bob,203.0.113.6,\ncarol,c@x.org,ws-carol,203.0.113.7,\n"
    )
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.7 ssh-ed25519 {KEY_A}\n{IID_B} ssh-ed25519 {KEY_B}\n")
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.6", "zab-spare-1"),
                            ec2_vm(IID_B, "203.0.113.7", "carol")])  # fmt: skip
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert f"the VM {IID_A} at its ip is alice's instance already: nothing changed" in out
    assert f"{IID_B} has another key pinned already" in out and "CHANGED" in out
    rows = {r["slug"]: r for r in ac.load_roster(str(roster))}  # still a roster that reads
    assert (rows["bob"]["instance"], rows["carol"]["instance"]) == ("", "")
    assert kh.read_text() == f"203.0.113.7 ssh-ed25519 {KEY_A}\n{IID_B} ssh-ed25519 {KEY_B}\n"


def test_rekey_never_writes_over_a_row_handed_another_vm_meanwhile(tmp_path, monkeypatch, capsys):
    """Codex round 2 on #1322: alice is handed a spare while the run reads EC2 (her `ip` is the
    spare's now): the instance found at her old address is no longer hers, and neither it nor
    her old key is recorded; bob's row, unchanged, is named by his instance."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
                      "bob,b@x.org,ws-bob,203.0.113.6,\n")  # fmt: skip
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")

    def read() -> list[dict]:  # the hand-over, as adopt_spare.py writes it, meanwhile
        roster.write_text(roster.read_text().replace(",203.0.113.5,", ",198.51.100.9,"))
        return [ec2_vm(IID_A, "203.0.113.5", "alice"), ec2_vm(IID_B, "203.0.113.6", "bob")]

    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(read, "us-west-2"))
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert "its row changed meanwhile (a hand-over?): nothing changed; rekey again" in out
    rows = {r["slug"]: r for r in ac.load_roster(str(roster))}
    found = (rows["alice"]["ip"], rows["alice"]["instance"], rows["bob"]["instance"])
    assert found == ("198.51.100.9", "", IID_B)
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n"


def test_rekey_writes_nothing_for_a_row_changed_after_its_check(tmp_path, monkeypatch, capsys):
    """Codex round 3 on #1322: the hand-over lands after `changed_meanwhile`'s read, before the
    write, which is guarded itself on the row's `ip` and empty `instance`: alice's row keeps its
    new address and no instance, reported; bob's is rekeyed. Carol's row is given alice's VM by
    hand while the run reads EC2: alice's instance is carol's then, and not taken either."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
                      "bob,b@x.org,ws-bob,203.0.113.6,\n")  # fmt: skip
    kh = tmp_path / "known_hosts"
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice"),
                            ec2_vm(IID_B, "203.0.113.6", "bob")])  # fmt: skip
    real = sh.changed_meanwhile

    def late(path, rows, scans):
        real(path, rows, scans)
        roster.write_text(roster.read_text().replace(",203.0.113.5,", ",198.51.100.9,"))

    monkeypatch.setattr(sh, "changed_meanwhile", late)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert sh.MEANWHILE in capsys.readouterr().out
    rows = {r["slug"]: r for r in ac.load_roster(str(roster))}
    found = (rows["alice"]["ip"], rows["alice"]["instance"], rows["bob"]["instance"])
    assert found == ("198.51.100.9", "", IID_B)
    # carol takes alice's VM by hand meanwhile (ORGANIZERS §7.2, a spare's address)
    monkeypatch.setattr(sh, "changed_meanwhile", real)
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
                      "carol,c@x.org,ws-carol,198.51.100.3,\n")  # fmt: skip

    def read() -> list[dict]:
        roster.write_text(roster.read_text().replace(",198.51.100.3,", f",203.0.113.5,{IID_A}"))
        return [ec2_vm(IID_A, "203.0.113.5", "alice")]

    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(read, "us-west-2"))
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--only", "alice",
                    "--rekey"]) == 1  # fmt: skip
    assert sh.MEANWHILE in capsys.readouterr().out
    assert {r["slug"]: r["instance"] for r in ac.read_roster(str(roster), ips=False)} == {
        "alice": "", "carol": IID_A,
    }  # fmt: skip


def test_rekey_never_writes_over_what_another_run_wrote_after_its_check(
    tmp_path, monkeypatch, capsys
):
    """Codex round 4 on #1322: after `changed_meanwhile`'s read, carol is given alice's VM by
    hand (her `instance`): the write refuses alice's, which another row holds (`unique`). Then
    another scan replaces the key pinned at alice's address meanwhile: the rekey copies nothing,
    and leaves that run's pin as it wrote it."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
                      "carol,c@x.org,ws-carol,198.51.100.3,\n")  # fmt: skip
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice")])
    real = sh.changed_meanwhile

    def carol(path, rows, scans):
        real(path, rows, scans)
        roster.write_text(roster.read_text().replace(",198.51.100.3,", f",198.51.100.3,{IID_A}"))

    monkeypatch.setattr(sh, "changed_meanwhile", carol)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert sh.MEANWHILE in capsys.readouterr().out
    assert {r["slug"]: r["instance"] for r in ac.read_roster(str(roster))} == {
        "alice": "", "carol": IID_A,
    }  # fmt: skip
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n")
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")

    def rescanned(path, rows, scans):
        real(path, rows, scans)
        kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_B}\n")  # a console-verified scan, say

    monkeypatch.setattr(sh, "changed_meanwhile", rescanned)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert "its pins changed meanwhile" in capsys.readouterr().out
    assert ac.read_roster(str(roster))[0]["instance"] == ""
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_B}\n"


@pytest.mark.parametrize("when", ["during the lookup", "after the check"])
def test_rekey_leaves_a_row_whose_fingerprints_were_recorded_meanwhile(
    tmp_path, monkeypatch, capsys, when
):
    """Codex round 5 on #1322: launch.py records alice's console fingerprints while the rekey
    runs, which may contradict the pin it checked against none: the row is left, while EC2 is
    read (`changed_meanwhile`) or after (the write's `guard`); a rekey again checks the pin."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance,host_keys\n"
                      "alice,a@x.org,ws-alice,203.0.113.5,,\n")  # fmt: skip
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")

    def record() -> None:
        roster.write_text(roster.read_text().replace(",203.0.113.5,,", ",203.0.113.5,,SHA256:new"))

    def read() -> list[dict]:
        if when == "during the lookup":
            record()
        return [ec2_vm(IID_A, "203.0.113.5", "alice")]

    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(read, "us-west-2"))
    real = sh.changed_meanwhile

    def check(*args) -> None:
        real(*args)
        if when == "after the check":
            record()

    monkeypatch.setattr(sh, "changed_meanwhile", check)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert sh.MEANWHILE in out and "0 key(s) written" in out
    row = ac.read_roster(str(roster))[0]
    assert (row["instance"], row["host_keys"]) == ("", "SHA256:new")
    # Codex round 6: nor the old pin under its instance, whichever step refused it
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n"


@pytest.mark.parametrize("had", [False, True])
@pytest.mark.parametrize("meanwhile", ["gone", "unreadable"])
def test_rekey_takes_its_pins_back_when_its_row_isnt_saved(
    tmp_path, monkeypatch, capsys, meanwhile, had
):
    """Codex round 7 on #1322: alice's row leaves the roster after the check, or the roster no
    longer reads, so its save fails whole: no pin of this run stays under her instance; one it
    had before the run (`had`) does."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n")
    kh = tmp_path / "known_hosts"
    pins = f"203.0.113.5 ssh-ed25519 {KEY_A}\n" + f"{IID_A} ssh-ed25519 {KEY_A}\n" * had
    kh.write_text(pins)
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice")])
    real = sh.changed_meanwhile

    def check(*args) -> None:
        real(*args)
        if meanwhile == "gone":
            roster.write_text("slug,email,host,ip,instance\n")
        else:  # a spare's name as a slug: `read_roster` refuses it
            roster.write_text(roster.read_text() + "zab-spare-1,s@x.org,,,\n")

    monkeypatch.setattr(sh, "changed_meanwhile", check)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert kh.read_text() == pins
    said = capsys.readouterr().out
    assert meanwhile == "unreadable" or (sh.MEANWHILE in said and "0 key(s) written" in said)


TWO = (
    "slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
    "bob,b@x.org,ws-bob,203.0.113.6,\n"
)
PINS = f"203.0.113.5 ssh-ed25519 {KEY_A}\n203.0.113.6 ssh-ed25519 {KEY_B}\n"


def test_rekey_takes_the_rows_it_named_from_the_save_not_a_second_read(
    tmp_path, monkeypatch, capsys
):
    """#1411, item 1: the roster doesn't read again once the save went through. The rows named by
    their instance keep the pins under it; they were reported as changed meanwhile, their pins
    taken back, though the roster named their instances."""
    roster, kh = tmp_path / "roster.csv", tmp_path / "known_hosts"
    roster.write_text(TWO)
    kh.write_text(PINS)
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice"),
                            ec2_vm(IID_B, "203.0.113.6", "bob")])  # fmt: skip
    real = sh.changed_meanwhile

    def unreadable(path: str) -> list[dict[str, str]]:
        raise OSError("Input/output error")

    def check(*args) -> None:  # the run's last read of its own before the save
        real(*args)
        monkeypatch.setattr(sh, "read_roster", unreadable)

    monkeypatch.setattr(sh, "changed_meanwhile", check)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 0
    out = capsys.readouterr().out
    assert out.count("rekeyed") == 2 and "2 key(s) written" in out, out
    assert [r["instance"] for r in ac.read_roster(str(roster))] == [IID_A, IID_B]
    pins = sh.read_known_hosts(kh)
    assert pins[IID_A] == f"{IID_A} ssh-ed25519 {KEY_A}"
    assert pins[IID_B] == f"{IID_B} ssh-ed25519 {KEY_B}"


@pytest.mark.parametrize(
    ("rekey", "blocked"), [(True, ".tmp"), (True, ".lock"), (False, ".tmp")],
    ids=["rekey, its write", "rekey, its lock", "a scan, its write"],
)  # fmt: skip
def test_a_first_write_of_known_hosts_that_fails_is_said_and_changes_nothing(
    tmp_path, monkeypatch, capsys, rekey, blocked
):
    """#1411: `known_hosts`' first write fails, or its lock can't be had, before the roster's
    save: one line and exit 1, where the run ended in a traceback, both files as they were.
    The same command works once the file can be written."""
    roster, kh = tmp_path / "roster.csv", tmp_path / "known_hosts"
    roster.write_text(TWO)
    kh.write_text(PINS if rekey else "")
    before = roster.read_text(), kh.read_text()
    if rekey:
        lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice"),
                                ec2_vm(IID_B, "203.0.113.6", "bob")])  # fmt: skip
    keyscan = FakeKeyscan({"203.0.113.5": KEY_A, "203.0.113.6": KEY_B})
    monkeypatch.setattr(sh, "subprocess_runner", keyscan)
    argv = ["--roster", str(roster), "--known-hosts", str(kh), *["--rekey"] * rekey]
    in_the_way = tmp_path / f"known_hosts{blocked}"
    in_the_way.mkdir()  # an open for writing fails there, for any user
    assert sh.main(argv) == 1
    said = capsys.readouterr()
    assert said.err.startswith("known_hosts NOT written: ") and str(kh) in said.err
    assert "No key was recorded, and the roster is as it was" in said.err and not said.out
    assert (roster.read_text(), kh.read_text()) == before
    in_the_way.rmdir()
    assert sh.main(argv) == 0
    assert "2 key(s) written" in capsys.readouterr().out


@pytest.mark.parametrize("save", ["refuses alice", "fails whole"])
def test_rekey_names_each_pin_it_couldnt_take_back(tmp_path, monkeypatch, capsys, save):
    """#1411, item 1: `known_hosts` can't be written after the save, which didn't take alice's
    row (another address by then), or failed whole. Each row whose pin stays is named, with the
    command that removes it, and the run exits 1, where it ended in a traceback; bob's row, which
    the first save took, keeps his pin and gets no command. The command takes that line alone,
    never a key of another type under the same instance (Codex on #1675)."""
    roster, kh = tmp_path / "roster.csv", tmp_path / "known hosts"  # a path the shell would split
    roster.write_text(TWO)
    other = f"{IID_A} ssh-rsa AAAAB3NzaC1yc2E=\n"
    kh.write_text(PINS + other)
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice"),
                            ec2_vm(IID_B, "203.0.113.6", "bob")])  # fmt: skip
    check, write, writes = sh.changed_meanwhile, sh.write_known_hosts, []

    def late(*args) -> None:
        check(*args)
        if save == "refuses alice":
            roster.write_text(TWO.replace(",203.0.113.5,", ",198.51.100.9,"))
        else:  # a spare's name as a slug: the roster no longer reads
            roster.write_text(TWO + "zab-spare-1,s@x.org,,,\n")

    def once(*args, **kw) -> None:
        writes.append(args)
        if len(writes) > 1:
            raise OSError(28, "No space left on device")
        write(*args, **kw)

    monkeypatch.setattr(sh, "changed_meanwhile", late)
    monkeypatch.setattr(sh, "write_known_hosts", once)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    said, whole = capsys.readouterr(), save == "fails whole"
    assert bool(said.out) != whole  # no table when the roster wasn't written, as before
    assert "No space left on device" in said.err and ("roster NOT written" in said.err) == whole
    commands = dict(
        line.strip().split(": ", 1) for line in said.err.splitlines() if "sed -i" in line
    )
    left = {"alice": IID_A} | ({"bob": IID_B} if whole else {})
    assert commands.keys() == left.keys()
    if not whole:
        assert [r["instance"] for r in ac.read_roster(str(roster))] == ["", IID_B]
        assert f"not named, but its pin under {IID_A} stays" in said.out
        assert sh.MEANWHILE not in said.out and "2 key(s) written" in said.out
    assert set(left.values()) <= set(sh.read_known_hosts(kh))
    for command in commands.values():
        subprocess.run(shlex.split(command), check=True, capture_output=True)  # noqa: S603
    kept = "" if whole else f"{IID_B} ssh-ed25519 {KEY_B}\n"
    assert sorted(kh.read_text().splitlines()) == sorted((PINS + other + kept).splitlines())


def test_rekey_refuses_a_row_recorded_in_another_region(tmp_path, monkeypatch, capsys):
    """#1411, item 2: the run reads us-west-2. Alice's VM is there, but her row records another
    region: named, every script would refuse her row as `Addresses.host` does. Bob's VM isn't
    there, as his row says: his region is named, not a missing VM. Carol's row records the run's
    region, dave's none: both are named. Then alice's region is recorded while a run reads EC2:
    her row is left."""
    roster, kh = tmp_path / "roster.csv", tmp_path / "known_hosts"
    head = "slug,email,host,ip,instance,region\n"
    roster.write_text(head + "alice,a@x.org,ws-alice,203.0.113.5,,eu-west-2\n"
                      "bob,b@x.org,ws-bob,203.0.113.6,,us-east-2\n"
                      "carol,c@x.org,ws-carol,203.0.113.7,,us-west-2\n"
                      "dave,d@x.org,ws-dave,203.0.113.8,,\n"
                      "erin,e@x.org,ws-erin,,,us-east-2\n")  # fmt: skip
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")
    iid_c, iid_d = "i-0cccccccccccccccc", "i-0dddddddddddddddd"
    vms = [ec2_vm(IID_A, "203.0.113.5", "alice"), ec2_vm(iid_c, "203.0.113.7", "carol"),
           ec2_vm(iid_d, "203.0.113.8", "dave")]  # fmt: skip
    lookup_of(monkeypatch, vms)
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert "alice's VM is in eu-west-2, not us-west-2: nothing changed" in out
    assert "bob's VM is in us-east-2, not us-west-2: nothing changed" in out
    assert "no live VM of the scope at its ip (none): nothing changed" in out  # erin's: no `ip`
    rows = ac.read_roster(str(roster))
    assert [r["instance"] for r in rows] == ["", "", iid_c, iid_d, ""]
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n"
    # the reason is `Addresses.host`'s, for the same row once named
    with pytest.raises(ValueError, match=f"alice's VM {IID_A} is in eu-west-2, not us-west-2"):
        ac.Addresses(lambda: vms, "us-west-2").host(rows[0] | {"instance": IID_A})
    roster.write_text(head + "alice,a@x.org,ws-alice,203.0.113.5,,\n")

    def read() -> list[dict]:
        roster.write_text(head + "alice,a@x.org,ws-alice,203.0.113.5,,eu-west-2\n")
        return vms

    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(read, "us-west-2"))
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert sh.MEANWHILE in capsys.readouterr().out
    assert ac.read_roster(str(roster))[0]["instance"] == ""


def test_rekey_changes_nothing_when_ec2_doesnt_answer(tmp_path, monkeypatch, capsys):
    """Codex round 7 on #1322: the rekey's read failing, it says so and changes nothing."""
    roster = tmp_path / "roster.csv"
    text = "slug,email,host,ip,instance\nalice,a@x.org,ws-alice,203.0.113.5,\n"
    roster.write_text(text)
    kh = tmp_path / "known_hosts"

    def read() -> list[dict]:
        raise OSError("Connect timeout")

    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(read, "us-west-2"))
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert "EC2's read of the workshop's VMs failed (Connect timeout)" in capsys.readouterr().err
    assert roster.read_text() == text and not kh.exists()


def test_rekey_never_copies_a_pin_the_console_contradicts(tmp_path, monkeypatch, capsys):
    """Codex round 3 on #1322: the key pinned at alice's address is not one her VM's console
    printed (an earlier VM's at a reused Elastic IP, say): nothing changes, for a verified
    scan."""
    roster = tmp_path / "roster.csv"
    roster.write_text("slug,email,host,ip,instance,host_keys\n"
                      "alice,a@x.org,ws-alice,203.0.113.5,,SHA256:other\n")  # fmt: skip
    kh = tmp_path / "known_hosts"
    kh.write_text(f"203.0.113.5 ssh-ed25519 {KEY_A}\n")
    lookup_of(monkeypatch, [ec2_vm(IID_A, "203.0.113.5", "alice")])
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    out = capsys.readouterr().out
    assert "MISMATCH" in out and FP_A in out and "not one its console printed" in out
    assert ac.read_roster(str(roster))[0]["instance"] == ""
    assert kh.read_text() == f"203.0.113.5 ssh-ed25519 {KEY_A}\n"
    # Codex round 4: no pin at its address, one under its instance that the console contradicts
    kh.write_text(f"{IID_A} ssh-ed25519 {KEY_A}\n")
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh), "--rekey"]) == 1
    assert f"the key pinned under {IID_A} is not one its console printed" in (
        capsys.readouterr().out
    )
    assert ac.read_roster(str(roster))[0]["instance"] == ""


def test_a_first_pin_is_recorded_only_if_the_vm_is_still_where_it_was_scanned(
    tmp_path, monkeypatch, capsys
):
    """Codex on #1322: nothing vouches for a key scanned without the console's fingerprints but
    where it was scanned; a VM that has left that address since (stopped, its address another
    VM's) gets no pin."""
    roster = tmp_path / "roster.csv"
    roster.write_text(f"slug,email,host,ip,instance\nalice,a@x.org,ws-alice,,{IID_A}\n")
    kh = tmp_path / "known_hosts"
    moved = iter([[ec2_vm(IID_A, "198.51.100.20", "alice")],
                  [ec2_vm(IID_A, "198.51.100.20", "alice", state="stopped")]])  # fmt: skip
    monkeypatch.setattr(sh, "lookup", lambda o, r, always=False: ac.Addresses(
        lambda: next(moved), "us-west-2"))  # fmt: skip
    monkeypatch.setattr(sh, "subprocess_runner", FakeKeyscan({"198.51.100.20": KEY_B}))
    assert sh.main(["--roster", str(roster), "--known-hosts", str(kh)]) == 1
    assert f"{IID_A} is no longer at 198.51.100.20: nothing recorded" in capsys.readouterr().out
    assert not kh.exists()
