"""The Python programs of `deploy.sh`'s laptop half, under this interpreter (#988).

deploy.sh runs them with the deployer's `python3`, whatever version their machine has (3.12 or
newer, BOOTSTRAP §1): the summaries of uv.lock and build-constraints.txt in every review
(`LOCK_PY`, `PINS_PY`) and `build_config`'s check of pyproject.toml before a `--wheel` build. The
deploy rig's tests (marked `deploy_rig`) run them inside deploy.sh, but a pull request runs those
under 3.12 alone, the admin server's Python. So here each program is taken from deploy.sh as it
stands and run as deploy.sh runs it (`python3 -I -c PROGRAM …`) under the interpreter of the run,
which CI's `test (3.x, workshop)` jobs make 3.12, 3.13 and 3.14. The `--wheel` build itself runs
the pinned hatchling, none of zab's code, and is left to the rig.
"""

import json
import pathlib
import re
import subprocess
import sys

import pytest
import upgrade_files

from zab.admin import bot, fleet, upgradehelper

ROOT = pathlib.Path(__file__).resolve().parents[2]
TEXT = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
PROGRAMS = dict(re.findall(r"^(LOCK_PY|PINS_PY|RECORDED_PY)='(.*?)'$", TEXT, re.S | re.M))
(BUILD_CONFIG,) = re.findall(r"python3 -I -c '(import sys, tomllib\n.*?)' 2>&1\)", TEXT, re.S)


def run(program: str, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    argv = [sys.executable, "-I", "-c", program, *args]
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, check=False)  # noqa: S603


def summary(tmp_path: pathlib.Path, name: str, old: str, new: str) -> subprocess.CompletedProcess:
    (tmp_path / "old").write_text(old)
    (tmp_path / "new").write_text(new)
    return run(PROGRAMS[name], str(tmp_path / "old"), str(tmp_path / "new"))


def test_the_programs_are_found_in_deploy_sh():
    assert sorted(PROGRAMS) == ["LOCK_PY", "PINS_PY", "RECORDED_PY"]
    assert "def load(path)" in PROGRAMS["LOCK_PY"] and "def load(path)" in PROGRAMS["PINS_PY"]
    assert BUILD_CONFIG.rstrip().endswith('print(" ".join(bad))')


def wheel(name: str, digest: str, host: str = "https://files.pythonhosted.org") -> str:
    return f'{{ url = "{host}/{name}-py3-none-any.whl", hash = "sha256:{digest * 64}" }}'


OLD_LOCK = f"""\
version = 1
requires-python = ">=3.11"

[[package]]
name = "fakecli"
version = "1.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{wheel("fakecli", "a")}]

[[package]]
name = "httpx"
version = "1.0"
source = {{ registry = "https://pypi.org/simple" }}
wheels = [{wheel("httpx", "b")}]
"""
NEW_LOCK = f"""\
version = 1
requires-python = ">=3.12"

[[package]]
name = "fakecli"
version = "1.0"
source = {{ registry = "https://pypi.org/simple" }}
dependencies = [{{ name = "httpx", marker = "sys_platform == 'linux'" }}]
wheels = [{wheel("fakecli", "c")}]

[[package]]
name = "new\\nline"
version = "2.0"
source = {{ registry = "https://example.org/simple" }}
wheels = [{wheel("other", "d", "https://example.org")}]
"""


def bot_reads(tmp_path, data: bytes) -> tuple[str, str]:
    """The release and files_tree the bot's ledger ends with, its lines copied from `data` as
    `bot.copy_deploys` copies deploys.jsonl's."""
    (tmp_path / "copied.jsonl").write_bytes(data)
    ledger = fleet.Ledger()
    for n, line in bot._read_lines(str(tmp_path / "copied.jsonl")):
        ledger.observe({"event": "upgrade", "source": fleet.DEPLOYS, "line_sha256": str(n),
                        "deploy": bot._deploy_value(line)})  # fmt: skip
    return ledger.release, ledger.files_tree


def test_the_deploy_records_reader_takes_whole_records_of_the_release_alone(tmp_path):
    """`RECORDED_PY`, `base_is_running`'s reader (#1422 item 1c; #1460's Codex, rounds 1 and 2):
    the commit of the last bootstrap or upgrade record of the release, each line read as JSON
    on its own: a cut line, a line joined to another, another release's or kind's record, a
    nesting too deep to read, and a blank line are skipped; "" for none."""

    def record(**fields) -> str:
        return json.dumps(fields, separators=(",", ":"))

    a, b = "a" * 40, "b" * 40
    lines = [
        record(event="bootstrap", version="v0.3.1", commit=a),
        '{"event":"upgrade","version":"v0.3.1","commit":"cc' + record(event="wheel", commit=b),
        record(event="upgrade", version="v0.3.2", commit=b),
        record(event="wheel", version="v0.3.1", commit=b),
        "[" * 100000,
        "",
        '{"event":"upgrade","version":"v0.3.1","commit":"dd',
    ]
    done = run(PROGRAMS["RECORDED_PY"], "v0.3.1", stdin="\n".join(lines) + "\n")
    assert (done.returncode, done.stdout) == (0, a + "\n"), done.stderr
    for commit in (a + "\n", a[:39], a + "a", "A" * 40, 40, b + "b" * 24):  # #1460's Codex,
        last = record(event="upgrade", version="v0.3.1", commit=commit)  # round 3: checked
        said = run(PROGRAMS["RECORDED_PY"], "v0.3.1", stdin="\n".join([*lines, last])).stdout
        taken = (b + "b" * 24) if commit == b + "b" * 24 else ""
        assert said == taken + "\n", commit
        data = "\n".join([*lines, last]).encode()  # the bot's copy too (#1462 item 25)
        # the same record, its commit by `fleet`'s wider pattern (7 to 64 digits, for display)
        shown = isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{7,64}", commit)
        said = f"v0.3.1+{commit[:12] if shown else 'unknown'}"
        assert bot_reads(tmp_path, data)[0] == said, commit
    assert run(PROGRAMS["RECORDED_PY"], "v0.9.9", stdin="\n".join(lines)).stdout == "\n"


def test_the_deploy_records_reader_reads_as_the_servers_reader_does(tmp_path):
    """`RECORDED_PY` and the server's own readers, `upgradehelper.deployed` (the upgrade's plan)
    and `upgrade_files.deployed` (`!upgrade-files`, #1462 item 6), on the same bytes (#1460's
    Codex, round 5): a whole UTF-8 record naming A, then one naming B that the server
    can't read as UTF-8 JSON (UTF-16 or 32, a BOM, a NUL after its brace) is skipped by both, so
    A; two records on one line split by a CR, which a text file splits, are two to both, so B;
    and a byte that isn't UTF-8 stops both. Before, `json.loads` given bytes guessed UTF-16 or
    32, or dropped the BOM, and took B. A record naming B that holds a `[` or a second `{` is
    skipped by both before any parse, deploy.sh writing none (#1460's review, B1): nested 20,000
    deep, which `json` parses on 3.14 and refuses on 3.12 (the server's), or 9,999 deep, about
    the limit of 3.12 and 3.13, which moved with the caller's stack and split the readers on one
    Python; and, flat enough to parse anywhere, an array or an object inside it, which took B in
    both before, so that the rule is shown in each reader on every Python CI runs. Before #1462
    item 6, `upgrade_files` took B from the array, the object and any nesting its Python parses
    (20,000 deep on 3.14), and raised where its Python refused one. The bot's copy into the
    audit log, which gives `!version` its release (#1462 item 25), takes the same record in each
    case but one: a byte that isn't UTF-8 makes its own line unreadable there, never stops the
    bots. Before, it took B from UTF-16, UTF-32, the BOM, the array and the object, and A from
    the two records a CR splits."""

    def record(commit: str, **more) -> str:
        return json.dumps(
            {"event": "upgrade", "version": "v0.3.1", "commit": commit, "files_tree": "f" * 64}
            | more
        )

    def nested(depth: int) -> bytes:  # B's record, a value `depth` arrays deep
        return (record(b)[:-1] + ', "x": ' + "[" * depth + "]" * depth + "}").encode()

    a, b = "a" * 40, "b" * 40
    first = record(a).encode() + b"\n"
    cases = {
        "utf-16-le": (first + record(b).encode("utf-16-le") + b"\n", a),
        "utf-32-le": (first + record(b).encode("utf-32-le") + b"\n", a),
        "bom": (first + record(b).encode("utf-8-sig") + b"\n", a),
        "nul": (first + record(b).encode() + b"\0\n", a),
        "cr": (record(a).encode() + b"\r" + record(b).encode() + b"\n", b),
        "not utf-8": (first + record(b).encode() + b"\n\xff\n", None),
        "20,000 deep": (first + nested(20_000) + b"\n", a),
        "9,999 deep": (first + nested(9_999) + b"\n", a),
        "an array": (first + record(b, x=[1]).encode() + b"\n", a),
        "an object": (first + record(b, x={"y": 1}).encode() + b"\n", a),
    }
    for name, (data, commit) in cases.items():
        (tmp_path / upgradehelper.DEPLOYS).write_bytes(data)
        try:
            server = upgradehelper.deployed(upgradehelper.Paths(opt=str(tmp_path)), "v0.3.1")
        except UnicodeDecodeError:
            server = None
        argv = [sys.executable, "-I", "-c", PROGRAMS["RECORDED_PY"], "v0.3.1"]
        done = subprocess.run(argv, input=data, capture_output=True, check=False)  # noqa: S603
        laptop = done.stdout.decode().strip() if done.returncode == 0 else None
        try:
            files = upgrade_files.deployed(tmp_path, "v0.3.1")[0]
        except UnicodeDecodeError:
            files = None
        assert server == laptop == files == commit, (name, server, laptop, files, done.stderr)
        assert bot_reads(tmp_path, data) == (f"v0.3.1+{(commit or b)[:12]}", "f" * 64), name


def test_the_lock_summary_shows_each_change_without_a_hash(tmp_path):
    """`LOCK_PY`: a lock-level field, a package at the same version with other files and a new
    dependency, one removed, one new from elsewhere, every string as JSON (D32)."""
    done = summary(tmp_path, "LOCK_PY", OLD_LOCK, NEW_LOCK)
    assert done.returncode == 0, done.stderr
    pypi = '"https://pypi.org/simple"'
    assert done.stdout.splitlines() == [
        '  (the lock) "requires-python": ">=3.11" -> ">=3.12"',
        f'  "fakecli" "1.0" -> "1.0"  {pypi}  ** SAME VERSION, OTHER FILES',
        '      "1.0" "dependencies": +{"marker": "sys_platform == \'linux\'", "name": "httpx"}',
        f'  "httpx" "1.0" -> (removed)  {pypi}',
        '  "new\\nline" (new) -> "2.0"  "https://example.org/simple"  ** NOT FROM PyPI'
        "  ** A FILE NOT ON files.pythonhosted.org",
    ]
    assert "sha256" not in done.stdout


def test_a_lock_the_summary_cant_read_fails_it(tmp_path):
    """deploy.sh then shows the raw diff in its place (`as_data`)."""
    assert summary(tmp_path, "LOCK_PY", OLD_LOCK, "[[package]\n").returncode != 0


def test_the_pins_summary_reads_every_hash_and_shows_the_rest_as_written(tmp_path):
    """`PINS_PY`: a hash on the pin's own line and after it, a requirement that isn't a pin. The
    hash on the pin's own line is the same in both: only the one after it changed."""
    old = f"fakebackend==1.0 --hash=sha256:{'b' * 64} \\\n    --hash=sha256:{'a' * 64}\n"
    new = (
        f"# pinned\nfakebackend==1.0 --hash=sha256:{'b' * 64} \\\n    --hash=sha256:{'c' * 64}\n"
        'other[cli]==2.0 ; python_version < "3.12"\n'
    )
    done = summary(tmp_path, "PINS_PY", old, new)
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        "  fakebackend 1.0 -> 1.0  ** SAME VERSION, OTHER HASHES",
        '  other[cli]==2.0 ; python_version < "3.12" (new) -> (as written)',
    ]


RIG_PYPROJECT = """\
[build-system]
requires = ["hatchling==1.0"]
build-backend = "hatchling.build"

[project]
name = "zulip-agent-bridge"
version = "0.3.1"
"""


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        ("", ""),
        ("\n[tool.uv]\nsources = {}\n", "tool.uv"),
        ('\n[tool.hatch.build.hooks.custom]\npath = "hook.py"\n', "tool.hatch"),
        ('dynamic = ["readme"]\n', "project.dynamic"),  # in [project], the table above
    ],
)
def test_the_build_config_check_names_what_would_steer_the_build(extra, said):
    done = run(BUILD_CONFIG, stdin=RIG_PYPROJECT + extra)
    assert (done.returncode, done.stdout.strip()) == (0, said), done.stderr


def test_the_build_config_check_passes_this_trees_pyproject_and_refuses_bad_toml():
    """The pyproject.toml a release ships passes (#436); one that isn't TOML stops the build."""
    done = run(BUILD_CONFIG, stdin=(ROOT / "pyproject.toml").read_text())
    assert (done.returncode, done.stdout.strip()) == (0, ""), done.stderr
    assert run(BUILD_CONFIG, stdin="[build-system\n").returncode != 0
