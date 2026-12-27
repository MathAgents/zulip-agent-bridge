"""#1413: `workshop/ami/build.sh` pipes no download into a shell and fetches with curl only
through its check: uv and Miniforge come from one release each, checked against its SHA-256 (what
uv, conda, elan and git download themselves isn't this file's subject); and the three keys it writes
into Claude Code's `~/.claude.json` were read from the pinned Claude Code."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tarfile

import pytest

from zab import pins

ROOT = pathlib.Path(__file__).resolve().parents[2]
AMI = ROOT / "workshop" / "ami"
BUILD_SH = AMI / "build.sh"
#: A pipe into a shell, whatever runs it: `| sh`, `| sudo -u agent bash`, `| as_agent env A=b zsh`
PIPED = re.compile(r"\|&?\s*(?:[\w./=\"$:{}-]+\s+)*?[\"']?(?:/\S*/)?(?:ba|da|z|k)?sh\b(?![.\w/-])")
FETCH = re.compile(r"\b(?:curl|wget)\b")
#: A program that is a shell's or the shell's own reading of what a download printed or saved:
#: `bash <(curl …)`, `sh -c "$(curl …)"`, `. <(curl …)`, `eval "$(wget …)"`, `curl … -o f; sh f`
SUBSTITUTED = re.compile(
    r"(?:\b(?:ba|da|z|k)?sh\b|\beval\b|\bsource\b|(?:^|[;&|\s])\.\s)[^;&|]*[<$]\(\s*(?:curl|wget)\b"
)
THEN_RUN = re.compile(r"\b(?:curl|wget)\b.*(?:;|&&|\|\|).*\b(?:(?:ba|da|z|k)?sh|chmod)\b")
#: What the build ran until #1413, which the rules below must refuse
WERE = (
    "as_agent bash -c 'curl -LsSf https://astral.sh/uv/install.sh | sh -s -- --no-modify-path'",
    "as_agent bash -c 'curl -fsSL https://github.com/conda-forge/miniforge/releases/latest/"
    "download/Miniforge3-Linux-x86_64.sh -o /tmp/miniforge.sh && bash /tmp/miniforge.sh -b'",
    "curl -fsSL https://claude.ai/install.sh | sudo -u agent -H bash -s 2.1.311",
)


def code_of(text: str) -> list[str]:
    """The lines that run: comments dropped, a line continued with a backslash joined."""
    lines = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    return re.sub(r"\\\n\s*", " ", "\n".join(lines)).splitlines()


def fetch_checked() -> str:
    found = re.search(r"^fetch_checked\(\) \{.*?^\}$", BUILD_SH.read_text(), re.M | re.S)
    assert found, "fetch_checked"
    return found.group(0)


def test_no_download_is_piped_to_a_shell_or_fetched_unchecked():
    """No file of workshop/ami pipes anything into a shell. In build.sh only `fetch_checked`
    downloads with curl or wget, so a downloaded script can't be run before its check, and each
    call of it names a pin. No other file runs what it downloads in the other shapes above, a
    line at a time (#1651's review, N1), nor saves what curl or wget fetches, which a later line
    could run: the tools' checks alone fetch, and pipe the answer on."""
    assert PIPED.search(WERE[0]) and PIPED.search(WERE[2])
    assert all(FETCH.search(line) for line in WERE) and THEN_RUN.search(WERE[1])
    for line in (
        "bash <(curl -fsSL u)",
        'sudo sh -c "$(curl u)"',
        'eval "$(wget -qO- u)"',
        ". <(curl u)",
    ):
        assert SUBSTITUTED.search(line), line
    for path in sorted(p for p in AMI.rglob("*") if p.is_file() and p.suffix != ".md"):
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:  # a key or an archive: no script
            continue
        for shape in (PIPED, SUBSTITUTED, THEN_RUN):
            assert not [ln for ln in code_of(text) if shape.search(ln)], (path, shape.pattern)
        fetches = [ln for ln in code_of(text) if FETCH.search(ln)]
        if path.name == "tools.toml":
            saved = re.compile(r"\bwget\b|\s(?:-\w*[oO]\b|--output|--remote-name)|>")
            assert fetches and not [ln for ln in fetches if saved.search(ln)]
        elif path != BUILD_SH:
            assert not fetches, path
    text = BUILD_SH.read_text()
    code = code_of(text.replace(fetch_checked(), ""))
    fetches = [ln for ln in code if FETCH.search(ln)]
    assert len(fetches) == 1 and "$APT install -y" in fetches[0], fetches  # the package curl
    assert not [ln for ln in code if "releases/latest" in ln]
    calls = [ln.strip() for ln in code if re.search(r"\bfetch_checked ", ln)]
    assert len(calls) >= 11
    for call in calls:
        assert re.match(r'fetch_checked "\$(\{PARI_DATA_SHA256\[|\w*SHA256")', call), call


def test_the_images_uv_is_the_servers_pin():
    """One uv, by one SHA-256: the image's, the admin server's (deploy.sh) and the one
    trust_fix_remote.py gives an older VM (`test_the_remote_pins_are_the_repositorys`)."""
    build = BUILD_SH.read_text()
    deploy = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
    for ours, theirs in (("UV_VERSION", "UV_VERSION"), ("UV_SHA256", "UV_SHA256_x86_64")):
        (mine,) = re.findall(rf"^{ours}=(\S+)$", build, re.M)
        assert re.findall(rf"^{theirs}=(\S+)$", deploy, re.M) == [mine]


def run_step(
    tmp_path: pathlib.Path,
    start: str,
    end: str,
    served: bytes,
    digest: tuple[str, str],
    env: dict[str, str] | None = None,
    close: str = "",
    before: str = "",
):
    """build.sh from `start` to `end` (then `close`), its pin `digest[0]` set to `digest[1]`,
    where curl serves `served`, `before` run first: the result and the URLs asked for. as_agent
    is the test's user, as build.sh has it but for its sudo."""
    text = BUILD_SH.read_text()
    step = before + text[text.index(start) : text.index(end, text.index(start))]
    step, n = re.subn(rf"^{digest[0]}=\S+$", f"{digest[0]}={digest[1]}", step, flags=re.M)
    assert n == 1
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    (tmp_path / "served").write_bytes(served)
    log = tmp_path / "curl.log"
    log.unlink(missing_ok=True)
    (stubs / "curl").write_text(
        '#!/bin/bash\nout=\nfor a in "$@"; do case $a in https://*) echo "$a" >> "$CURL_LOG" ;; '
        'esac; done\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
        'cat "$SERVED" > "$out"\n'
    )
    (stubs / "curl").chmod(0o755)
    script = "set -euo pipefail\nlog() { :; }\n"
    script += 'as_agent() { env HOME="$AGENT_HOME" PATH="$AGENT_HOME/.local/bin:$PATH" "$@"; }\n'
    env = {
        **(env or {}),
        "PATH": f"{stubs}:/usr/bin:/bin",
        "SCRATCH": str(tmp_path / "tmp"),
        "AGENT_HOME": str(tmp_path / "home"),
        "CURL_LOG": str(log),
        "SERVED": str(tmp_path / "served"),
    }
    res = subprocess.run(  # noqa: S603
        ["bash", "-c", script + fetch_checked() + "\n" + step + close],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return res, log.read_text().splitlines() if log.exists() else []


needs_gnu = pytest.mark.skipif(
    not (shutil.which("bash") and shutil.which("sha256sum") and os.access("/usr/bin/install", 1)),
    reason="needs bash and GNU coreutils, as on the builder",
)


PARI = "https://pari.math.u-bordeaux.fr/pub/pari"


@needs_gnu
@pytest.mark.parametrize(
    ("answers", "asked", "source"),
    [
        ({"unix": "pinned"}, 1, "unix"),
        ({"debian": "pinned"}, 3, "debian"),  # PARI's site doesn't answer
        ({"unix": "wrong", "snapshot": "pinned"}, 4, "snapshot"),
        ({"unix": "wrong", "OLD": "wrong", "debian": "wrong"}, 4, None),
    ],
)
def test_paris_source_comes_from_the_first_site_that_has_the_pinned_file(
    tmp_path, answers, asked, source
):
    """#1789: step 3's own call of `fetch_checked`, with a stand-in curl whose sites each serve
    the pinned file, serve another, or don't answer (curl's exit 28). PARI's site is asked first
    and Debian's snapshot last, each with a bound on the connection attempt; a wrong file is named
    with its SHA-256 and the next site asked; and where no site has the pinned file, the build
    stops with both digests and every URL, before anything uses what came."""
    text = BUILD_SH.read_text()
    (url,) = re.findall(r'^PARI_URL="(.*)"$', text, re.M)
    assert url == PARI
    start = text.index('fetch_checked "$PARI_SHA256"')
    call = text[start : text.index("  tar -xzf", start)]
    sites = tmp_path / "sites"
    sites.mkdir()
    for site, what in answers.items():
        (sites / site).write_text(what if what == "pinned" else f"an error page of {site}")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "curl").write_text(
        '#!/bin/bash\necho "$*" >> "$CURL_LOG"\nurl= out=\n'
        "while [ $# -gt 0 ]; do\n"
        "  case $1 in -o) out=$2; shift ;; https://*) url=$1 ;; esac; shift\ndone\n"
        "case $url in */unix/*) site=unix ;; */OLD/*) site=OLD ;; *//deb.*) site=debian ;;\n"
        "  *) site=snapshot ;; esac\n"
        '[ -e "$SITES/$site" ] || exit 28\ncat "$SITES/$site" > "$out"\n'
    )
    (stubs / "curl").chmod(0o755)
    pin = hashlib.sha256(b"pinned").hexdigest()
    res = subprocess.run(  # noqa: S603
        ["bash", "-c", f"set -euo pipefail\n{fetch_checked()}\n{call}\ntouch used\n"],  # noqa: S607
        cwd=tmp_path,
        env={
            "PATH": f"{stubs}:/usr/bin:/bin",
            "CURL_LOG": str(tmp_path / "curl.log"),
            "SITES": str(sites),
            "src": str(tmp_path),
            "PARI_URL": PARI,
            "PARI_VERSION": "2.17.4",
            "PARI_SHA256": pin,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    urls = [
        f"{PARI}/unix/pari-2.17.4.tar.gz",
        f"{PARI}/OLD/2.17/pari-2.17.4.tar.gz",
        "https://deb.debian.org/debian/pool/main/p/pari/pari_2.17.4.orig.tar.gz",
        "https://snapshot.debian.org/archive/debian/20261224T000000Z/pool/main/p/pari/"
        "pari_2.17.4.orig.tar.gz",
    ]
    calls = (tmp_path / "curl.log").read_text().splitlines()
    assert [re.findall(r"https://\S+", c) for c in calls] == [[u] for u in urls[:asked]]
    assert all(" --connect-timeout 20 " in c and " --retry 5 " in c for c in calls)
    wrong = {
        site: hashlib.sha256(f"an error page of {site}".encode()).hexdigest()
        for site, what in answers.items()
        if what == "wrong"
    }
    for site, digest in wrong.items():
        named = f"{urls[['unix', 'OLD', 'debian'].index(site)]}: another file, SHA-256 {digest}"
        assert f"{named}, expected {pin}\n" in res.stderr
    if source:
        assert res.returncode == 0, res.stderr
        assert (tmp_path / "pari-2.17.4.tar.gz").read_text() == "pinned"
        assert (tmp_path / "used").exists() and "mismatch" not in res.stderr
    else:
        assert res.returncode == 1 and not (tmp_path / "used").exists()
        last = res.stderr.splitlines()[-1]
        assert last.startswith("checksum mismatch or download failed: " + " ".join(urls))
        assert last.endswith(f"SHA-256 {wrong['debian']}, expected {pin}")


@needs_gnu
def test_step_4_places_the_checked_uv_and_runs_no_other(tmp_path):
    """Step 4 downloads the pin's tarball alone, and places its `uv` and `uvx`, mode 0755, over
    whatever was there, which it never runs; another tarball stops the build, nothing placed."""
    mark = tmp_path / "ran"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in ("uv", "uvx"):
            info = tarfile.TarInfo(f"uv-x86_64-unknown-linux-gnu/{name}")
            info.size, info.mode = len(name), 0o755
            tar.addfile(info, io.BytesIO(name.encode()))
    bin_ = tmp_path / "home" / ".local" / "bin"
    bin_.mkdir(parents=True)
    (bin_ / "uv").write_text(f"#!/bin/sh\necho ran >> '{mark}'\necho 'uv 9.9.9'\n")
    (bin_ / "uv").chmod(0o755)
    receipt = tmp_path / "home" / ".config" / "uv" / "uv-receipt.json"  # an older image's
    receipt.parent.mkdir(parents=True)
    receipt.write_text("{}")
    before = (bin_ / "uv").read_bytes()
    ends = ("UV_VERSION=", 'log "python venv ~/venv"')
    res, asked = run_step(tmp_path, *ends, buf.getvalue(), ("UV_SHA256", "0" * 64))
    assert res.returncode == 1 and "expected " + "0" * 64 in res.stderr, res.stderr
    assert (bin_ / "uv").read_bytes() == before and not (bin_ / "uvx").exists()
    pin = hashlib.sha256(buf.getvalue()).hexdigest()
    res, asked = run_step(tmp_path, *ends, buf.getvalue(), ("UV_SHA256", pin))
    assert res.returncode == 0, res.stderr
    (url,) = asked
    assert re.fullmatch(
        r"https://github\.com/astral-sh/uv/releases/download/\d+\.\d+\.\d+/"
        r"uv-x86_64-unknown-linux-gnu\.tar\.gz",
        url,
    )
    for name in ("uv", "uvx"):
        assert (bin_ / name).read_text() == name and (bin_ / name).stat().st_mode & 0o777 == 0o755
    assert not mark.exists()
    assert not receipt.exists()  # `uv self update` needs it (Codex round 1 on #1651)


@needs_gnu
def test_step_9_runs_only_the_checked_miniforge(tmp_path):
    """Miniforge's installer runs once its SHA-256 matched, in batch mode (`-b`) into
    ~/miniforge, from a file whose name ends in `.sh`, as it demands; another file stops the
    build and never runs."""
    ran = tmp_path / "ran"
    installer = f'#!/bin/sh\necho "$0 $*" >> "{ran}"\n'.encode()
    (tmp_path / "home").mkdir()
    ends = ("MINIFORGE_VERSION=", "  # 10.9's `sage --version` prints")
    more = {"env": {"WITH_SAGE": "1", "SAGE_VERSION": "10.9"}, "close": "\nfi\n"}
    res, asked = run_step(tmp_path, *ends, installer, ("MINIFORGE_SHA256", "0" * 64), **more)
    assert res.returncode == 1 and "expected " + "0" * 64 in res.stderr, res.stderr
    assert not ran.exists()
    pin = hashlib.sha256(installer).hexdigest()
    res, asked = run_step(tmp_path, *ends, installer, ("MINIFORGE_SHA256", pin), **more)
    assert res.returncode == 0, res.stderr
    (url,) = asked
    version = r"(\d+\.\d+\.\d+-\d+)"
    assert re.fullmatch(
        r"https://github\.com/conda-forge/miniforge/releases/download/"
        rf"{version}/Miniforge3-\1-Linux-x86_64\.sh",
        url,
    )
    (line,) = ran.read_text().splitlines()
    assert re.fullmatch(rf"/\S+\.sh -b -p {re.escape(str(tmp_path / 'home'))}/miniforge", line)


#: How a verification row says what it read; a pin's row must (docs/verification.d/README.md)
INSTALL_CONFIG = re.compile(r"Install configuration of Claude Code (\d+\.\d+\.\d+): `(\{[^`]*\})`")


def test_the_install_configuration_was_read_at_the_pin():
    """build.sh writes the keys of `~/.claude.json` that the pin's own `claude install` writes.
    They are in no documentation, so a pin bump must read them again: this fails until a row of
    the verification log gives them for `pins.CLAUDE_VERSION`. Run that release's `claude install
    <version>` in a scratch HOME, or read its code, then add the row, with this sentence."""
    rows = (ROOT / "docs" / "DECISIONS.md").read_text().splitlines()
    for path in sorted((ROOT / "docs" / "verification.d").glob("*.md")):
        rows += path.read_text().splitlines()
    read = dict(m.groups() for row in rows if row.startswith("| 20")
                for m in INSTALL_CONFIG.finditer(row))  # fmt: skip
    assert pins.CLAUDE_VERSION in read, f"no row reads {pins.CLAUDE_VERSION}'s `claude install`"
    (call,) = re.findall(r"^data\.update\((installMethod=.*)\)$", BUILD_SH.read_text(), re.M)
    node = ast.parse(f"dict({call})", mode="eval").body
    assert isinstance(node, ast.Call)
    written = {kw.arg: ast.literal_eval(kw.value) for kw in node.keywords}
    assert json.loads(read[pins.CLAUDE_VERSION]) == written


def test_both_smokes_check_the_doctors_lines():
    """Both smoke tests read `claude doctor` once and check that DISABLE_UPDATES is what turns
    updates off, that the install method is `native`, and that no warning about it is there.
    The lines are 2.1.311's own (docs' verification log, #1413)."""
    import build_ami

    build = BUILD_SH.read_text()
    good = (
        "Running: native (2.1.311)\nConfig install method: native\n"
        "Auto-updates: disabled (set by env: DISABLE_UPDATES)\nNo installation issues found.\n"
    )
    warned = good.replace("method: native", "method: not set") + (
        "- Running native installation but config install method is 'not set'\n"
    )
    old = good.replace("DISABLE_UPDATES", "DISABLE_AUTOUPDATER")
    for text in (build[build.index("# --- 13. smoke") :], build_ami.SMOKE_SCRIPT):
        start = text.index("doctor=$(as_agent ")
        lines = text[start:].splitlines()[:4]
        assert "claude" in lines[0] and all(ln.startswith("check ") for ln in lines[1:]), lines
        check = next(ln for ln in text.splitlines() if ln.startswith("check() {"))
        for said, fails in ((good, 0), (warned, 2), (old, 1), ("", 2)):
            out = subprocess.run(  # noqa: S603
                ["bash", "-c", "\n".join([check, "doctor=$1", *lines[1:]]), "_", said],  # noqa: S607
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            assert len(out) == 3 and sum(ln.startswith("FAIL ") for ln in out) == fails, out


@needs_gnu
def test_the_scripts_scratch_goes_at_its_end_and_agent_can_read_it(tmp_path):
    """#1413, item 7: every directory build.sh downloads into or unpacks in is under SCRATCH,
    which its EXIT trap removes, also where a step fails and with Go's read-only directories in
    it, the exit status kept; and the script's umask leaves what it writes there readable to
    agent, whatever umask it was started with."""
    text = BUILD_SH.read_text()
    code = code_of(text[: text.index("# --- 13. smoke")])
    made = [ln for ln in code if "mktemp -d" in ln]
    assert len(made) >= 12 and "SCRATCH=$(mktemp -d /tmp/zab-build.XXXXXX)" in made
    assert [ln for ln in made if '=$(mktemp -d -p "$SCRATCH"' not in ln] == [made[0]]
    umask = text.index("\numask 022")
    start = text.index("SCRATCH=$(mktemp")
    end = text.index("\n", text.index('chmod 0755 "$SCRATCH"'))
    assert text.index("set -euo pipefail") < umask < start < end < text.index("# --- 1.")
    lines = text[start:end].replace("/tmp/", f"{tmp_path}/")  # noqa: S108 - not used, rewritten
    script = f"umask 077\nset -euo pipefail\n{text[umask + 1 : text.index(chr(10), umask + 1)]}\n"
    script += f'{lines}\nd=$(mktemp -d -p "$SCRATCH"); echo x > "$d/f"\n'
    script += 'stat -c %a "$SCRATCH" "$d/f"; mkdir -p "$d/a/b"; chmod 0555 "$d/a/b" "$d/a"\n'
    for last, code_ in (("true", 0), ("exit 3", 3), ("false", 1)):
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", script + last],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        assert (res.returncode, res.stdout.split()) == (code_, ["755", "644"]), res.stderr
        assert not list(tmp_path.iterdir())


@needs_gnu
@pytest.mark.skipif(not shutil.which("jq"), reason="needs jq, as codex_members does")
def test_step_5_places_the_checked_codex_and_runs_none(tmp_path):
    """#1413, item 6: step 5 places the pinned package at every run, checked before anything
    reads it. A Codex already linked, in the pin's own directory and ready to say the pin's
    version, is replaced and never run; another package stops the build, nothing changed."""
    mark = tmp_path / "ran"
    names = ("bin/codex", "bin/codex-code-mode-host", "codex-path/rg", "codex-resources/bwrap")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name in (*names, "codex-package.json"):
            data = b"{}" if name.endswith(".json") else name.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    old = tmp_path / "home/.local/lib/codex-9.9.9/bin"
    old.mkdir(parents=True)
    for name in ("codex", "codex-code-mode-host"):
        (old / name).write_text(f"#!/bin/sh\necho ran >> '{mark}'\necho 'codex-cli 9.9.9'\n")
        (old / name).chmod(0o755)
    link = tmp_path / "home/.local/bin/codex"
    link.parent.mkdir()
    link.symlink_to(old / "codex")
    before = (old / "codex").read_bytes()
    members = re.search(r"^codex_members\(\) \{.*?^\}$", BUILD_SH.read_text(), re.M | re.S)
    assert members
    sudo = 'sudo() { if [ "$1" = -u ]; then shift 2; "$@"; else mkdir -p "${@: -1}"; fi; }\n'
    setup = f"{members[0]}\n{sudo}CODEX_VERSION=9.9.9\nAGENT=agent\nCODEX_PKG_SHA256=0\n"

    def step(digest: str):
        return run_step(
            tmp_path,
            'log "codex $CODEX_VERSION"',
            '# Codex config (README.md, "What the image holds")',
            buf.getvalue(),
            ("CODEX_PKG_SHA256", digest),
            before=setup,
        )

    res, _asked = step("0" * 64)
    assert res.returncode == 1 and "expected " + "0" * 64 in res.stderr, res.stderr
    assert (old / "codex").read_bytes() == before and link.resolve() == old / "codex"
    pin = hashlib.sha256(buf.getvalue()).hexdigest()
    res, asked = step(pin)
    assert res.returncode == 0, res.stderr
    assert asked == [
        "https://github.com/openai/codex/releases/download/rust-v9.9.9/"
        "codex-package-x86_64-unknown-linux-musl.tar.gz"
    ]
    assert link.resolve().read_text() == "bin/codex" and link.resolve() == old / "codex"
    assert (old.parent / "codex-package.sha256").read_text() == pin + "\n"
    assert not mark.exists()


@needs_gnu
def test_no_claude_runs_where_the_gate_refuses_the_placed_file(tmp_path):
    """#1413, item 9: step 6 whole, on a builder where the placed file isn't the pin's though
    the download's check passed (here a stand-in that serves another program): the build stops,
    and neither that program nor any claude ran, wherever in the step its first run is."""
    text = BUILD_SH.read_text()
    step = text[text.index('log "claude $CLAUDE_VERSION"') : text.index("# --- 7. zab")]
    assert '"$AGENT_HOME/.local/bin/claude" mcp get lmfdb' in step
    mark, home = tmp_path / "ran", tmp_path / "home"
    (home / ".local/bin").mkdir(parents=True)
    script = "set -euo pipefail\nlog() { :; }\nsudo() { :; }\n"
    script += 'as_agent() { env HOME="$AGENT_HOME" PATH="$AGENT_HOME/.local/bin:$PATH" "$@"; }\n'
    script += f"fetch_checked() {{ printf '#!/bin/sh\\necho ran >> {mark}\\n' > \"$2\"; }}\n"
    env = {"PATH": "/usr/bin:/bin", "SCRATCH": str(tmp_path), "AGENT_HOME": str(home)}
    env |= {"CLAUDE_VERSION": "2.1.311", "CLAUDE_SHA256": "0" * 64, "LMFDB_MCP_URL": "u"}
    res = subprocess.run(  # noqa: S603
        ["bash", "-c", script + step],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 1 and "isn't the pinned binary (above)" in res.stderr, res.stderr
    assert (home / ".local/share/claude/versions/2.1.311").exists() and not mark.exists()


@needs_gnu
def test_the_claude_json_merge_replaces_the_file_whole(tmp_path):
    """#1413, item 7: `~/.claude.json` is written beside and renamed into place, so that a write
    cut short leaves the old file: the old inode, kept here by a hard link, is as it was. The
    other keys and the file's mode stay."""
    (program,) = re.findall(r"claude\.json\" <<'PY'\n(.*?)\nPY$", BUILD_SH.read_text(), re.M | re.S)
    path, old = tmp_path / "claude.json", tmp_path / "old"
    path.write_text('{"mine": 1}')
    path.chmod(0o600)
    os.link(path, old)
    run = ["/usr/bin/python3", "-I", "-", str(path)]
    subprocess.run(run, input=program, text=True, check=True)  # noqa: S603
    assert old.read_text() == '{"mine": 1}'
    merged = json.loads(path.read_text())
    assert merged["mine"] == 1 and merged["installMethod"] == "native"
    assert path.stat().st_mode & 0o777 == 0o600
    path.unlink()  # none before: made, private to agent
    subprocess.run(run, input=program, text=True, check=True)  # noqa: S603
    assert path.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["claude.json", "old"]
