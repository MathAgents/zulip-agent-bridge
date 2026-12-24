"""#1335 (the review of #1333): push_config's reads of a damaged or lying wheel, beside the admin
bot's. For each of the 17 wheels that review built, and one more (Codex round 1 on #1343),
push_config's dry run (`main`, which the bot's `!rollout` runs) and `!adopt-spare`'s check
(`actions.adoption_check`, which reads the same wheel with `kept.lacking` and
`kept.pins_refusal` before the spare is retagged, and which `!status` shows) have the same
outcome, and refuse it in the same words. #1364: both check a server wheel against the SHA-256
deploy.sh recorded first, and read `zab/config.py` and `zab/pins.py` as Python compiles them.
#1462: and both refuse one with no record, so these wheels are recorded as damaged as they are,
which the readers' own refusals are then of."""

from __future__ import annotations

import ast
import errno
import hashlib
import io
import json
import pathlib
import re
import struct
import zipfile
from collections.abc import Callable

import push_config as pc
import pytest

from admin.botkit import record_wheel
from zab.admin import actions, kept
from zab.admin.config import RELEASE_PATTERNS, parse_admin_config

from .test_admin_push import on_server
from .test_power import ADMIN_TOML

ROOT = pathlib.Path(__file__).resolve().parents[2]
WHEEL = "zulip_agent_bridge-0.2.27-py3-none-any.whl"
CONFIG = "class BridgeConfig:\n    machine: str = ''\n    multi_party: bool = True\n"
PINS = (ROOT / "src/zab/pins.py").read_text(encoding="utf-8")
#: The admin server's wheels, which the bot's refusals name (`kept._damaged`).
SERVER = "/var/lib/zab-admin/releases/wheels"
#: Their remedy, in every refusal of a wheel that deploy.sh must place again (#1462)
AGAIN = (
    "move it aside, then have deploy.sh place and record it again. A deployer's one command for "
    'both, on their machine (BOOTSTRAP §11): `cd ~/zab-v0.2.27 && ssh -t "$HOST" "echo | sudo '
    "flock /run/zab-admin-deploy.lock tee -a /opt/zab-admin/deploys.jsonl && sudo -u zab-admin "
    f'mv --backup=numbered -t /var/lib/zab-admin/releases {SERVER}/{WHEEL}" && '
    'workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --wheel v0.2.27`'
)


def central(data: bytearray, member: bytes = b"zab/pins.py") -> int:
    """Where `member`'s entry in the central directory starts."""
    at = struct.unpack("<I", data[data.rindex(b"PK\x05\x06") + 16 :][:4])[0]
    while True:
        n, m, k = struct.unpack("<HHH", data[at + 28 : at + 34])
        if data[at + 46 : at + 46 + n] == member:
            return at
        at += 46 + n + m + k


def local(data: bytearray) -> int:
    """Where `zab/pins.py`'s local header starts, as its central directory entry lists it."""
    return struct.unpack("<I", data[central(data) + 42 :][:4])[0]


def crc(d: bytearray) -> None:
    d[central(d) + 16] ^= 0xFF


def compressed_size_cut(d: bytearray) -> None:  # the deflate stream ends early
    at = central(d) + 20
    d[at : at + 4] = struct.pack("<I", struct.unpack("<I", d[at : at + 4])[0] // 2)


def central_signature(d: bytearray) -> None:
    d[central(d)] ^= 0xFF


def local_signature(d: bytearray) -> None:
    d[local(d)] ^= 0xFF


def local_name(d: bytearray) -> None:  # cp437, no UTF-8 flag: another name than the central one
    d[local(d) + 30 + 4] = 0xF0


def local_name_utf8(d: bytearray) -> None:  # the flag says UTF-8, and the name isn't
    d[local(d) + 7] |= 0x08
    d[local(d) + 30 + 4] = 0xFF


def extract_version(d: bytearray) -> None:  # 6.4, past zipfile's 6.3 (Codex round 1, #1343)
    d[central(d) + 6] = 64


def config_name(d: bytearray) -> None:  # the directory lists `zab/Config.py`: it opens
    d[central(d, b"zab/config.py") + 46 + 4] = ord("C")  # (#1343's review, B1)


def central_name_utf8(d: bytearray) -> None:
    at = central(d)
    d[at + 9] |= 0x08
    d[at + 46 + 4] = 0xFF


def encrypted(d: bytearray) -> None:
    d[central(d) + 8] |= 0x01


def size_understated(d: bytearray) -> None:
    at = central(d) + 24
    d[at : at + 4] = struct.pack("<I", 10)


OVER = 2 * 1024 * 1024  # twice the cap both read (`pc.WHEEL_MEMBER_MAX`, `kept._CONFIG`)


def size_over_the_cap(d: bytearray) -> None:
    at = central(d) + 24
    d[at : at + 4] = struct.pack("<I", OVER)


def truncated(d: bytearray) -> None:
    del d[local(d) + 40 :]


def not_a_zip(d: bytearray) -> None:
    d[:] = b"not a zip at all\n" * 10


Damage = Callable[[bytearray], None]
WHOLE = {"zab/config.py": CONFIG, "zab/pins.py": PINS}
#: A byte UTF-8 doesn't decode, in a string, undeclared: no Python takes it (#1364)
LATIN_1 = PINS.encode() + "X = 'é'\n".encode("latin-1")
#: Each wheel: its members, written in order, a damage done to the bytes, and what both say:
#: `pins` or `no pins` where both take it; otherwise the bot's refusal (`adoption_check`), a
#: damaged copy's or the release's own (`kept._damaged`, `_too_long`, `pins_refusal`).
CASES: dict[str, tuple[list[tuple[str, str | bytes]], Damage | None, str]] = {
    "undamaged": ([*WHOLE.items()], None, "pins"),
    "crc": ([*WHOLE.items()], crc, "BadZipFile reading its zab/pins.py"),
    "compressed-size-cut": (
        [*WHOLE.items()], compressed_size_cut, "BadZipFile reading its zab/pins.py"),
    "central-signature": ([*WHOLE.items()], central_signature, "BadZipFile opening it"),
    "local-signature": ([*WHOLE.items()], local_signature, "BadZipFile reading its zab/pins.py"),
    "local-name": ([*WHOLE.items()], local_name, "BadZipFile reading its zab/pins.py"),
    "local-name-utf8": (
        [*WHOLE.items()], local_name_utf8, "UnicodeDecodeError reading its zab/pins.py"),
    "central-name-utf8": ([*WHOLE.items()], central_name_utf8, "UnicodeDecodeError opening it"),
    "extract-version": ([*WHOLE.items()], extract_version, "NotImplementedError opening it"),
    "encrypted": ([*WHOLE.items()], encrypted, "RuntimeError reading its zab/pins.py"),
    "size-understated": ([*WHOLE.items()], size_understated, "BadZipFile reading its zab/pins.py"),
    "size-over-the-cap": ([*WHOLE.items()], size_over_the_cap, "lists its zab/pins.py at"),
    "truncated": ([*WHOLE.items()], truncated, "BadZipFile opening it"),
    "not-a-zip": ([*WHOLE.items()], not_a_zip, "BadZipFile opening it"),
    "pins-a-directory": ([("zab/config.py", CONFIG), ("zab/pins.py/", "")], None, "no pins"),
    "pins-then-empty": ([*WHOLE.items(), ("zab/pins.py", "")], None, "no pins"),
    "empty-then-pins": ([("zab/config.py", CONFIG), ("zab/pins.py", ""), ("zab/pins.py", PINS)],
                        None, "pins"),
    "pins-not-utf8": ([("zab/config.py", CONFIG), ("zab/pins.py", LATIN_1)], None, "pins.py"),
    "config-name": ([*WHOLE.items()], config_name, "cannot read"),
    # a UTF-8 byte-order mark first, which Python takes in a source file (Codex round 3 on #1343)
    "config-bom": ([("zab/config.py", "\ufeff" + CONFIG), ("zab/pins.py", PINS)], None, "pins"),
    "pins-bom": ([("zab/config.py", CONFIG), ("zab/pins.py", "\ufeff" + PINS)], None, "pins"),
    "config-syntax": ([("zab/config.py", "class (\n"), ("zab/pins.py", PINS)], None,
                      "config.py"),  # the release's own (#1343's review, N3; #1364)
}  # fmt: skip


def adoption(wheels: pathlib.Path) -> str:
    """`!adopt-spare`'s refusal of a fleet at v0.2.27 whose wheel is in `wheels`, or ""."""
    (workshop,) = parse_admin_config(ADMIN_TOML).workshops
    row, pattern = actions.Row("alice", "203.0.113.1"), re.compile(RELEASE_PATTERNS["final"])
    fleet = actions.Fleet(workshop, (row,), (), pattern, release="v0.2.27", settings=())
    return actions.adoption_check(fleet, str(wheels))[0]


@pytest.mark.parametrize("case", list(CASES))
def test_a_rollout_and_an_adoption_agree_on_every_damaged_wheel(
    tmp_path, monkeypatch, capsys, case
):
    """Each damage that the bot refuses, push_config refuses before any VM, exit 2, in the
    bot's words: `refusing: ` before a damaged copy's, and without what only an adoption says
    (`, then adopt`, and who reads it). One the bot takes, push_config takes, with the pins it
    expects. Before #1335, push_config rolled out the local header's non-UTF-8 name and the
    non-UTF-8 `zab/pins.py` as releases without pins, gave a wheel that doesn't open the tag's
    remedy, and the bot refused a central non-UTF-8 name with a bare codec message. Before
    #1343's review, push_config gave the tag's remedy to a wheel that opens and lists no
    `zab/config.py`, and took one whose `zab/config.py` doesn't parse, which the bot refused."""
    members, damage, expected = CASES[case]
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    with zipfile.ZipFile(wheels / WHEEL, "w", zipfile.ZIP_DEFLATED) as whl:
        for name, text in members:
            if name in whl.namelist():  # a duplicate, as a damaged wheel may hold
                with pytest.warns(UserWarning, match="Duplicate name"):
                    whl.writestr(name, text)
            else:
                whl.writestr(name, text)
    if damage:
        data = bytearray((wheels / WHEEL).read_bytes())
        damage(data)
        (wheels / WHEEL).write_bytes(bytes(data))
    record_wheel(wheels / WHEEL)
    bot = adoption(wheels)
    monkeypatch.setattr(pc, "SERVER_WHEELS", wheels)  # the bot's `--wheel`, with its remedy
    monkeypatch.setattr(pc, "load_roster", lambda path: [])
    rolled = []
    monkeypatch.setattr(pc, "run_parallel", lambda *a, **k: rolled.append(1) or [])
    code = pc.main(["--roster", "r.csv", "--wheel", str(wheels / WHEEL), "--dry-run"])
    out, err = capsys.readouterr()
    if expected in ("pins", "no pins"):
        assert (bot, code, err) == ("", 0, ""), (bot, err)
        left = "agent CLIs: left as they are (this release names no pins: zab/pins.py)"
        assert (left in out.splitlines()) == (expected == "no pins"), out
        return
    if expected in ("config.py", "pins.py"):  # the release's own file: another copy is no
        assert bot.startswith(f"the release's zab/{expected}: doesn't parse: ")  # better (#1364)
        assert bot.endswith(f": give the fleet a release whose zab/{expected} parses")
    elif expected == "cannot read":  # its zab/config.py: no `refusing: ` (#1343's review, B1)
        assert bot == f"cannot read zab/config.py of the wheel {WHEEL}: {AGAIN}"
    elif expected.startswith("lists"):  # either: its refusal names both remedies
        assert bot.startswith(f"{WHEEL} lists its zab/pins.py at {OVER} bytes, over the ")
    else:
        assert bot == f"{WHEEL} is damaged ({expected}): {AGAIN}"
    said = bot.replace(", then adopt", "")  # an adoption's own next step, and its own read
    said = said.replace("the bot reads to check its pins", "push_config reads of it")
    said = said if said.startswith(("the release's ", "cannot read ")) else f"refusing: {said}"
    assert code == 2 and not rolled
    assert on_server(err, wheels) == f"{said}\n"


def test_a_wheel_that_doesnt_open_names_its_own_remedy(tmp_path, monkeypatch, capsys):
    """#1335 (N3): a `--wheel` from anywhere but the server's wheels that doesn't open is
    refused as a damaged copy, with that file's remedy, as its damaged members are (#1279);
    one with no file at its path is still unknown, with the tag's remedy, as before."""
    monkeypatch.setattr(pc, "load_roster", lambda path: [])
    monkeypatch.setattr(pc, "run_parallel", lambda *a, **k: pytest.fail("rolled out"))
    dist = tmp_path.resolve() / "dist"
    dist.mkdir()
    (dist / WHEEL).write_bytes(b"not a zip at all\n")
    assert pc.main(["--roster", "r.csv", "--wheel", str(dist / WHEEL), "--dry-run"]) == 2
    assert capsys.readouterr().err == (
        f"refusing: {WHEEL} is damaged (BadZipFile opening it): replace {dist / WHEEL} with "
        "another copy of the release's wheel, such as one built again with uv build from its tag\n"
    )
    gone = str(tmp_path / WHEEL)
    assert pc.main(["--roster", "r.csv", "--wheel", gone, "--dry-run"]) == 2
    assert capsys.readouterr().err == (
        f"cannot read zab/config.py of the wheel {gone}: fetch the tag (git fetch --tags) or "
        "pass the release's --wheel\n"
    )


def build(wheels: pathlib.Path, members: list[tuple[str, str | bytes]]) -> pathlib.Path:
    """The wheel of v0.2.27 in `wheels`, with `members`, deflated, as hatchling builds one; no
    record names it yet (`record_wheel`, or `place`)."""
    wheels.mkdir(exist_ok=True)
    with zipfile.ZipFile(wheels / WHEEL, "w", zipfile.ZIP_DEFLATED) as whl:
        for name, text in members:
            whl.writestr(name, text)
    return wheels / WHEEL


def both(wheels: pathlib.Path, monkeypatch, capsys, wheel: pathlib.Path | None = None):
    """The bot's `!adopt-spare` check of the wheel in `wheels`, and push_config's dry run of
    `wheel` (that one, by default) with `wheels` the server's: (bot, exit, stdout, stderr). A
    refused one reaches no VM."""
    bot = adoption(wheels)
    monkeypatch.setattr(pc, "SERVER_WHEELS", wheels)
    monkeypatch.setattr(pc, "load_roster", lambda path: [])
    rolled = []
    monkeypatch.setattr(pc, "run_parallel", lambda *a, **k: rolled.append(1) or [])
    code = pc.main(["--roster", "r.csv", "--wheel", str(wheel or wheels / WHEEL), "--dry-run"])
    out, err = capsys.readouterr()
    assert code == 0 or not rolled
    return bot, code, out, on_server(err, wheels)


#: What Python makes of a release's file that starts so (the re-review of #1343's table, #1364),
#: or ends so (`made`): each read from its bytes as an import compiles it, by both
SOURCES: dict[str, bytes] = {
    "bom": b"\xef\xbb\xbf",
    "bom-utf8-cookie": b"\xef\xbb\xbf# -*- coding: utf-8 -*-\n",
    "bom-latin1-cookie": b"\xef\xbb\xbf# coding: latin-1\n",
    "latin1-cookie-latin1-byte": b"# coding: latin-1\nX = '\xe9'\n",
    "two-boms": b"\xef\xbb\xbf\xef\xbb\xbf",
    "utf16-bom": b"\xff\xfe",  # the rest in UTF-16
    "undeclared-latin1-byte": b"X = '\xe9'\n",  # at the end, as are the next three
    "deep": b"x = " + b"-" * 200_000 + b"1\n",  # the parser's MemoryError (#1343's review, N2)
    "null-byte": b"x = 1\x00\n",
    "return-at-top": b"return 1\n",  # the compiler's, not the parser's (Codex round 1, #1416)
}
#: Python's verdict on each, which every supported Python gives
COMPILES = {"bom": True, "bom-utf8-cookie": True, "bom-latin1-cookie": False,
            "latin1-cookie-latin1-byte": True, "two-boms": False, "utf16-bom": False,
            "undeclared-latin1-byte": False, "deep": False, "null-byte": False,
            "return-at-top": False}  # fmt: skip


def made(start: str, member: str) -> bytes:
    """The release's `member` (this test's `CONFIG`, or this checkout's pins) as `start` has it."""
    source = (CONFIG if member == "config.py" else PINS).encode()
    if start == "utf16-bom":
        return SOURCES[start] + source.decode().encode("utf-16-le")
    if start in ("undeclared-latin1-byte", "deep", "null-byte", "return-at-top"):
        return source + SOURCES[start]
    return SOURCES[start] + source


@pytest.mark.parametrize("member", ["config.py", "pins.py"])
@pytest.mark.parametrize("start", list(SOURCES))
def test_both_take_what_python_compiles_and_refuse_the_rest(
    tmp_path, monkeypatch, capsys, member, start
):
    """#1364 (Codex rounds 3 and 4 on #1343, its re-review's table): `zab/config.py` and
    `zab/pins.py` are read from their bytes as Python compiles them, by the bot and push_config
    alike: what an import takes, a declared encoding included, both take; what it refuses, both
    refuse, in the release's words and never with another copy as the remedy, nesting too deep
    included, never a traceback. Before, both decoded UTF-8, a BOM dropped: they took a BOM with
    a latin-1 cookie, which Python refuses, and refused a declared latin-1 byte."""
    raw = made(start, member)
    try:
        compile(raw, member, "exec", dont_inherit=True)
        python = True
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        python = False
    assert python == COMPILES[start]
    members = {"zab/config.py": CONFIG.encode(), "zab/pins.py": PINS.encode(), f"zab/{member}": raw}
    record_wheel(build(tmp_path / "wheels", [*members.items()]))
    bot, code, _, err = both(tmp_path / "wheels", monkeypatch, capsys)
    if python:
        assert (bot, code, err) == ("", 0, ""), (bot, err)
        return
    assert bot.startswith(f"the release's zab/{member}: doesn't parse: "), bot
    assert bot.endswith(f": give the fleet a release whose zab/{member} parses"), bot
    assert (code, err) == (2, f"{bot}\n")


def place(wheels: pathlib.Path, deploys: pathlib.Path, name: str = WHEEL) -> None:
    """deploy.sh's `place_wheel` record of the wheel there now, as `record wheel` writes it, after
    an older placing's and a line that isn't JSON: the SHA-256 the checks compare is the last."""
    sha = hashlib.sha256((wheels / WHEEL).read_bytes()).hexdigest()
    line = {
        "ts": "2026-12-07T00:00:00Z",
        "event": "wheel",
        "version": "v0.2.27",
        "commit": "c",
        "tree": "t",
        "files_tree": "f",
        "deployer": "root",
        "wheel": name,
        "sha256": sha,
    }
    older = dict(line, sha256="0" * 64)
    deploys.write_text(f"{json.dumps(older)}\nnot json\n{json.dumps(line)}\n")


def renamed(d: bytearray) -> None:  # the review of #1343's N1: `zab/pins.pz`, read as no pins
    d[central(d) + 46 + 10] = ord("z")


def unread(d: bytearray) -> None:  # a byte of `zab/__init__.py`'s data, which neither reads
    at = d.index(b"zab/__init__.py") + len("zab/__init__.py")
    d[at + 2] ^= 0xFF


OTHER = "zulip_agent_bridge-0.2.26-py3-none-any.whl"


#: Every function that reads a member of a wheel: the bot's (`zab.admin.kept`, and what calls it)
#: and push_config's, each of which has the one check first (`not_as_placed`).
READERS = {
    "kept.lacking": kept.lacking,
    "kept.pins_refusal": kept.pins_refusal,
    "kept.record": lambda wheel: kept.record({"alice": {}}, "v0.2.27", wheel),
    "artifact_config": lambda wheel: pc.artifact_config(wheel, ""),
    "release_pins": lambda wheel: pc.release_pins(wheel, ""),
    "release_models": lambda wheel: pc.release_models(wheel, ""),
    "release_revision": lambda wheel: pc.release_revision(wheel, ""),
    "release_keeps_codex": lambda wheel: pc.release_keeps_codex(wheel, ""),
}


@pytest.mark.parametrize("reader", list(READERS))
def test_no_reader_opens_a_server_wheel_that_no_record_names(tmp_path, monkeypatch, reader):
    """#1462: the refusal is the shared check's, so it holds in every reader, not in a rollout's
    plan alone, and it comes from the record: the wheel itself is never opened, as a zip or for
    its SHA-256. Here opening it fails the test; it is a whole wheel, which each would take."""
    wheel = build(tmp_path / "wheels", [*WHOLE.items()])
    monkeypatch.setattr(pc, "SERVER_WHEELS", tmp_path / "wheels")
    real = open

    def opened(path, *args, **kwargs):
        assert str(path) != str(wheel), "the wheel was opened"
        return real(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", opened)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: pytest.fail("opened as a zip"))
    try:
        said = READERS[reader](str(wheel))
    except ValueError as exc:  # push_config's `WheelRefused` is one
        said = str(exc)
    assert on_server(str(said), tmp_path / "wheels") == (
        f"{WHEEL} can't be checked: {kept.DEPLOYS}, deploy.sh's record of the wheels it placed, "
        f"doesn't name it: {AGAIN}"
    )


def test_every_reader_of_a_wheel_has_the_check_first():
    """The tree's programs open a wheel as a zip in three functions, and each calls
    `not_as_placed` before it. deploy.sh's own `ZipFile` reads a wheel it has just built."""
    found = {}
    for path in [*(ROOT / "src").rglob("*.py"), *(ROOT / "workshop").rglob("*.py")]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            calls = sorted(
                (call.lineno, name)
                for call in ast.walk(node)
                if isinstance(call, ast.Call)
                and (name := ast.unparse(call.func).rsplit(".", 1)[-1])
                in ("ZipFile", "not_as_placed")
            )
            if any(name == "ZipFile" for _, name in calls):
                found[f"{path.stem}.{node.name}"] = [name for _, name in calls]
    order = ["not_as_placed", "ZipFile"]
    assert found == dict.fromkeys(
        ("kept.lacking", "kept.pins_refusal", "push_config.artifact_file"), order
    ), found


@pytest.mark.parametrize("damage", [None, renamed, unread], ids=["undamaged", "renamed", "unread"])
@pytest.mark.parametrize("record", [WHEEL, None, OTHER], ids=["placed", "none", "another"])
def test_a_server_wheel_is_checked_against_the_sha256_deploy_sh_recorded(
    tmp_path, monkeypatch, capsys, damage, record
):
    """#1364 (the review of #1343, N1): before any member is read, the bot and push_config
    compare a server wheel's SHA-256 with the one deploy.sh recorded as it placed it (the last
    `wheel` line of deploys.jsonl naming it), and refuse every damage alike, in the same words:
    one read as a release without pins (`zab/pins.py`'s name damaged in the central directory),
    and one in a member no check reads, which only each VM's `uv tool install` refused before.
    A wheel with no record of its own, copied by hand or left by an older deploy.sh cut before
    its record, is refused too, whatever its bytes (#1462): a server whose record names only
    another wheel, or that has no record at all. Before, both read it, and took those two
    damages, the first as a release without pins."""
    wheels = tmp_path / "wheels"
    build(wheels, [("zab/__init__.py", "#" * 64 + "\n"), *WHOLE.items()])
    deploys = tmp_path / "deploys.jsonl"
    monkeypatch.setattr(kept, "DEPLOYS", str(deploys))
    monkeypatch.setattr(pc, "DEPLOYS", deploys)
    if record:
        place(wheels, deploys, record)
    if damage:
        data = bytearray((wheels / WHEEL).read_bytes())
        damage(data)
        (wheels / WHEEL).write_bytes(bytes(data))
    bot, code, out, err = both(wheels, monkeypatch, capsys)
    if damage and record == WHEEL:
        why = "is damaged (its SHA-256 isn't the one deploy.sh recorded as it placed it)"
    elif record != WHEEL:
        why = (
            f"can't be checked: {deploys}, deploy.sh's record of the wheels it placed, doesn't "
            "name it"
        )
    else:
        assert (bot, code, err) == ("", 0, ""), (bot, err)
        assert "this release names no pins" not in out, out
        return
    said = f"{WHEEL} {why}: {AGAIN}"
    assert (bot, code, err) == (said, 2, f"refusing: {said}\n")


@pytest.mark.parametrize("member", ["config.py", "pins.py"])
def test_neither_side_runs_a_member(tmp_path, monkeypatch, capsys, member):
    """#1343's adversarial case, a parity row since the review of #1416 (its B1): a member
    that writes a marker file and raises `SystemExit` when it runs, then holds what the release
    needs, is read, never run, by both: each takes it, and no marker is written. A test of the
    readers' values alone wouldn't see the bot run it."""
    marker = tmp_path / "ran"
    runs = f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(7)\n"
    members = {"zab/config.py": CONFIG, "zab/pins.py": PINS}
    members[f"zab/{member}"] = runs + members[f"zab/{member}"]
    wheels = tmp_path / "wheels"
    record_wheel(build(wheels, [*members.items()]))
    bot, code, _, err = both(wheels, monkeypatch, capsys)
    assert (bot, code, err) == ("", 0, "")
    assert not marker.exists()


def test_a_hand_runs_wheel_is_never_checked_against_the_servers_record(
    tmp_path, monkeypatch, capsys
):
    """#1364: the record is the admin server's, of the wheels in its directory alone: a hand
    run's `dist/` wheel of the same name is read as before, whatever the record says."""
    wheels, dist = tmp_path / "wheels", tmp_path / "dist"
    build(wheels, [*WHOLE.items()])
    deploys = tmp_path / "deploys.jsonl"
    monkeypatch.setattr(kept, "DEPLOYS", str(deploys))
    monkeypatch.setattr(pc, "DEPLOYS", deploys)
    place(wheels, deploys)
    build(dist, [*WHOLE.items(), ("zab/__init__.py", "")])  # another build: another SHA-256
    _, code, _, err = both(wheels, monkeypatch, capsys, wheel=dist / WHEEL)
    assert (code, err) == (0, "")


@pytest.mark.parametrize("member", ["config.py", "pins.py"])
def test_the_tag_path_reads_bytes_and_refuses_what_python_does(
    tmp_path, monkeypatch, capsys, member
):
    """#1364 (the review of #1343, N2): `--tag` reads both files' bytes (`git_show`), never text
    with what isn't UTF-8 replaced, and refuses one Python won't compile as a wheel's: nesting
    too deep, which `config_fields`, `read_pins` and `release_revision` met with a traceback
    before, and a BOM with a latin-1 cookie. A declared latin-1 byte goes."""
    monkeypatch.setattr(pc, "load_roster", lambda path: [])
    monkeypatch.setattr(pc, "run_parallel", lambda *a, **k: [])
    files = {"config.py": CONFIG.encode(), "pins.py": PINS.encode(),
             # read under --if-idle too: an install that keeps the Codex daemon (#1350)
             "commands/service.py": b'parser.add_argument("--keep-codex")\n'}  # fmt: skip
    monkeypatch.setattr(pc, "git_show", lambda tag, name, runner=None: files[name])
    for start in ("deep", "bom-latin1-cookie", "latin1-cookie-latin1-byte"):
        files[member] = made(start, member)
        code = pc.main(["--roster", "r.csv", "--tag", "v0.2.27", "--if-idle", "10", "--dry-run"])
        err = capsys.readouterr().err
        if COMPILES[start]:
            assert (code, err) == (0, ""), err
            continue
        assert code == 2 and err.startswith(f"the release's zab/{member}: doesn't parse: "), err
        assert err.endswith(f": give the fleet a release whose zab/{member} parses\n"), err


def test_git_show_gives_the_tags_bytes(tmp_path, monkeypatch):
    """#1364: `git_show` gives a tag's file as its bytes, a latin-1 byte as it is, where the
    runner's text replaced it; None for a file the tag lacks."""
    import subprocess

    repo = tmp_path / "repo"
    (repo / "src" / "zab").mkdir(parents=True)
    raw = b"# coding: latin-1\nX = '\xe9'\n"
    (repo / "src" / "zab" / "pins.py").write_bytes(raw)
    who = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.org", "GIT_CONFIG_NOSYSTEM": "1",
           "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}  # fmt: skip
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"], ["tag", "v9.9.9"]):
        subprocess.run(["git", "-C", str(repo), *argv], env=who, check=True)  # noqa: S603, S607
    monkeypatch.setattr(pc, "CHECKOUT", repo)
    assert pc.git_show("v9.9.9", "pins.py") == raw
    assert pc.git_show("v9.9.9", "config.py") is None


class _EIO(io.FileIO):
    """A wheel that opens, whose read fails, as a disk's I/O error does."""

    def read(self, size=-1):
        raise OSError(errno.EIO, "Input/output error")


def test_a_record_or_a_recorded_wheel_that_cant_be_read_is_refused(tmp_path, monkeypatch, capsys):
    """Codex round 1 on #1416: deploy.sh's record, there but unreadable, and a wheel with a
    record whose read fails, are refused alike by both, never taken as unrecorded, where the
    readers may read enough of a damaged wheel to take it. No record at all is still none (the
    `none` cases above)."""
    wheels = tmp_path / "wheels"
    build(wheels, [*WHOLE.items()])
    deploys = tmp_path / "deploys.jsonl"
    deploys.mkdir()  # there, and no file to read: IsADirectoryError
    monkeypatch.setattr(kept, "DEPLOYS", str(deploys))
    monkeypatch.setattr(pc, "DEPLOYS", deploys)
    bot, code, _, err = both(wheels, monkeypatch, capsys)
    said = (
        f"{WHEEL} can't be checked: {deploys}, deploy.sh's record of the wheels it placed, can't "
        "be read (IsADirectoryError): make it readable as deploy.sh leaves it, root's, mode "
        '0644 (where its mode is the cause, a deployer runs `ssh -t "$HOST" sudo chmod 0644 '
        f"{deploys}`), then try again"
    )
    assert (bot, code, err) == (said, 2, f"refusing: {said}\n")
    deploys.rmdir()
    place(wheels, deploys)
    # a wheel larger than any release's is damaged, unread: a bound on what the bot's event
    # loop hashes (Codex round 2 on #1416)
    bound = kept.WHEEL_MAX
    for module in (kept, pc):
        monkeypatch.setattr(module, "WHEEL_MAX", 100)
    bot, code, _, err = both(wheels, monkeypatch, capsys)
    size = (wheels / WHEEL).stat().st_size
    said = (
        f"{WHEEL} is {size} bytes, over the 100 a check of a wheel reads. If the release's own "
        "wheel is that large, give the fleet a smaller release; if not, this copy is damaged: "
        f"{AGAIN}"
    )
    assert (bot, code, err) == (said, 2, f"refusing: {said}\n")
    for module in (kept, pc):
        monkeypatch.setattr(module, "WHEEL_MAX", bound)
    # the last line naming the wheel decides, a truncated SHA-256 in it too, never an older
    # line's (Codex round 3 on #1416)
    placed = deploys.read_text()
    said = (
        f"{WHEEL} can't be checked: the last line of {deploys} that records it holds no "
        f"SHA-256: {AGAIN}"
    )
    current = json.loads(placed.splitlines()[-1])
    for last in (current | {"sha256": "0123abc"}, current | {"sha256": None},
                 {k: v for k, v in current.items() if k != "sha256"}):  # fmt: skip
        deploys.write_text(placed + json.dumps(last) + "\n")  # missing or null: round 4
        bot, code, _, err = both(wheels, monkeypatch, capsys)
        assert (bot, code, err) == (said, 2, f"refusing: {said}\n"), last
    deploys.write_text(placed)

    def failing(path, mode="r", *args, **kwargs):
        return _EIO(path) if str(path).endswith(".whl") else open(path, mode, *args, **kwargs)

    monkeypatch.setattr(kept, "open", failing, raising=False)
    monkeypatch.setattr(pc, "open", failing, raising=False)
    bot, code, _, err = both(wheels, monkeypatch, capsys)
    said = f"{WHEEL} is damaged (OSError reading it): {AGAIN}"
    assert (bot, code, err) == (said, 2, f"refusing: {said}\n")
