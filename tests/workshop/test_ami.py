"""`workshop/ami/build.sh` (workshop/ami/README.md): package list and shell syntax, unrun."""

from __future__ import annotations

import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

BUILD_SH = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "ami" / "build.sh"

#: workshop/ami/README.md, "What the image holds": PARI/GP is built from source (D18), so its apt
#: packages are gone and the build needs GMP and readline headers; python3-dev stays for a
#: cypari2 source build (codex review round 1 on PR #19).
REQUIRED_APT = {
    "build-essential",
    "git",
    "python3",
    "python3-venv",
    "pipx",
    "tmux",
    "screen",
    "htop",
    "ripgrep",
    "jq",
    "unzip",
    "curl",
    "ssh-import-id",
    "libgmp-dev",
    "libreadline-dev",
    "libflint-dev",
    "gap",
    "python3-dev",
}


def apt_packages(script: str) -> set[str]:
    """The packages of the `apt-get install` command, following backslash continuations."""
    text = script.replace("\\\n", " ")
    m = re.search(r"(?:apt-get|\$APT) install[^\n]*", text)
    assert m, "no apt-get install line"
    words = m.group(0).split()
    return {w for w in words[words.index("install") + 1 :] if not w.startswith("-")}


def test_apt_packages_cover_the_workshop_list_and_cypari2_headers():
    text = BUILD_SH.read_text()
    packages = apt_packages(text)
    assert REQUIRED_APT <= packages
    # no apt PARI in our list (the 2.17.4 build is the gp on PATH), but no purge either: Ubuntu's
    # pari-gp comes in as gap-alnuth's dependency and must stay (codex review on #56, D18)
    assert not any(p.startswith(("pari-", "libpari")) for p in packages)
    assert "purge" not in text
    assert "gap-alnuth" in packages
    assert 'LoadPackage(\\"alnuth\\")' in text and '" = true' in text
    assert 'test "$(command -v gp)" = /usr/local/bin/gp' in text


def test_pari_is_built_from_source_with_pinned_checksums():
    """D18: PARI/GP 2.17.4 into /usr/local with GMP and readline; the source tarball and the five
    data packages are checked against recorded sha256 values, whichever site they come from."""
    text = BUILD_SH.read_text()
    assert 'PARI_VERSION="${PARI_VERSION:-2.17.4}"' in text
    assert re.search(r'PARI_SHA256="[0-9a-f]{64}"', text)
    for name in ("elldata", "galdata", "seadata", "galpol", "nflistdata"):
        assert re.search(rf'\[{name}\]="[0-9a-f]{{64}}"', text), name
    assert "./Configure --prefix=/usr/local --with-gmp --with-readline" in text
    assert "sudo make install" in text
    assert 'fetch_checked "$PARI_SHA256" "$src/pari-$PARI_VERSION.tar.gz"' in text
    assert '"$PARI_URL/OLD/${PARI_VERSION%.*}/pari-$PARI_VERSION.tar.gz"' in text  # next release
    assert "$PARI_URL/unix/OLD" not in text  # PARI has no such directory (#945)
    assert (
        'fetch_checked "${PARI_DATA_SHA256[$name]}" "$SCRATCH/$name.tgz"'
        ' "$PARI_URL/packages/$name.tgz"' in text
    )
    assert "curl -fsSL --retry 5 --retry-all-errors" in text  # a mirror cut a transfer short once
    pari = text.split("# --- 3. PARI", 1)[1].split("# --- 3b.", 1)[0]
    assert "sudo make install-nodata" in pari and "sudo make install " not in pari  # no TeX docs
    # pari-gp's /etc/gprc colours and cuts piped output (PM review on #60): deleted, and the
    # smoke test runs gp without -f so that any gprc would show
    assert "sudo rm -f /etc/gprc" in text and text.index("sudo rm -f /etc/gprc") > text.index(
        "gap-alnuth"
    )
    assert 'out=$(echo "matid(60)" | gp -q 2>/dev/null)' in text
    assert 'check bash -c "$GP_PLAIN"' in text and 'check as_agent bash -lc "$GP_PLAIN"' in text
    assert (
        "-C /usr/local/share/pari --strip-components=1" in text
    )  # the tarballs unpack as data/<name>/
    assert "sha256sum --check" in text
    # the smoke test exercises each data package (DECISIONS verification log, 2026-10-02)
    for probe in (
        'ellinit(\\"11a1\\")',
        "polgalois(x^8-2)",
        "ellsea(ellinit(",
        "galoisgetpol(10,1)",
        'nflist(\\"A5\\"',
    ):
        assert probe in text, probe
    assert "gp --version-short" in text
    # built before the venv: a cypari2 sdist build needs the headers (codex round 7 on PR #56)
    assert text.index("./Configure --prefix=/usr/local") < text.index(
        '--require-hashes -r "$FILES/venv-requirements.txt"'
    )


def magma_step(text: str) -> str:
    """build.sh's step 8, Magma."""
    return "# --- 8. Magma" + text.split("# --- 8. Magma")[1].split("# --- 9.")[0]


def run_magma_step(tmp_path: pathlib.Path, setup: str, start_fails: bool = False):
    """Step 8 under bash with `sudo` recorded and not run: (exit code, stdout, stderr, the sudo
    command lines, the unit file written). The paths it is given need not exist."""
    tmp_path.mkdir()
    calls, unit = tmp_path / "sudo-calls", tmp_path / "unit"
    stubs = (
        "set -euo pipefail\n"
        'log() { echo "==> $*"; }\n'
        "magma_layout() { echo flat; }\n"
        "grep() { return 1; }\n"  # the driver checks read /usr/local/magma/magma, absent here
        f'sudo() {{ printf "%s\\n" "$*" >> {calls}; if [ "$1" = tee ]; then cat > {unit}; fi\n'
        '  [ "$*" != "systemctl start magma-licence.service" ] || [ -z "$START_FAILS" ]; }\n'
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "MAGMA_TARBALL": "/nowhere/magma.tar.gz",
        "MAGMA_PASSFILE": "/nowhere/magmapassfile",
        "MAGMA_LICENCE_SETUP": setup,
        "START_FAILS": "1" if start_fails else "",
    }
    script = stubs + magma_step(BUILD_SH.read_text())
    run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)  # noqa: S603, S607 - build.sh's own step
    sudo = calls.read_text().splitlines() if calls.exists() else []
    return run.returncode, run.stdout, run.stderr, sudo, unit.read_text() if unit.exists() else ""


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_magma_step_installs_and_starts_the_licence_setup_without_reading_it(tmp_path):
    """#593: with MAGMA_LICENCE_SETUP the step installs the script root-only, writes and enables
    the unit and starts it once; a failed start stops the build; without it, Magma is installed
    and the log says the licence file must suffice. The script itself is never opened (its path
    here does not even exist)."""
    code, out, err, sudo, unit = run_magma_step(tmp_path / "a", "/nowhere/setup")
    assert code == 0, err
    assert "install -m 0644 /nowhere/magmapassfile /usr/local/magma/magmapassfile" in sudo
    assert sudo[-5:] == [
        "install -o root -g root -m 0700 /nowhere/setup /usr/local/sbin/magma-licence-setup",
        "tee /etc/systemd/system/magma-licence.service",
        "systemctl daemon-reload",
        "systemctl enable magma-licence.service",
        "systemctl start magma-licence.service",
    ]
    assert "ExecStart=/usr/local/sbin/magma-licence-setup" in unit.splitlines()
    code, out, err, sudo, unit = run_magma_step(tmp_path / "b", "/nowhere/x", start_fails=True)
    assert code == 1 and "the Magma licence setup failed" in err
    code, out, err, sudo, unit = run_magma_step(tmp_path / "c", "")
    assert code == 0, err
    assert "ln -sf /usr/local/magma/magma /usr/local/bin/magma" in sudo
    assert not any("magma-licence" in line for line in sudo) and unit == ""
    assert "no MAGMA_LICENCE_SETUP: Magma runs only where its licence file alone suffices" in out


def test_magma_is_optional_and_its_licence_setup_an_opaque_hook():
    """D19, D39 (#593): Magma only with the tarball and its licence file, installed to
    /usr/local/magma, the licence as /usr/local/magma/magmapassfile; the deployer's licence setup,
    optional, installed root-only and run as root at every boot by a oneshot ordered before
    logins and user services, with a bounded start and stop. build.sh never reads the script."""
    text = BUILD_SH.read_text()
    assert 'if [ -n "$MAGMA_TARBALL" ] && [ -z "$MAGMA_PASSFILE" ]; then' in text
    assert 'if [ -n "$MAGMA_LICENCE_SETUP" ] && [ -z "$MAGMA_TARBALL" ]; then' in text
    step = magma_step(text)
    assert 'sudo install -m 0644 "$MAGMA_PASSFILE" /usr/local/magma/magmapassfile' in step
    assert "sudo ln -sf /usr/local/magma/magma /usr/local/bin/magma" in step
    install = (
        'sudo install -o root -g root -m 0700 "$MAGMA_LICENCE_SETUP"'
        " /usr/local/sbin/magma-licence-setup"
    )
    assert install in step
    unit = step.split("magma-licence.service >/dev/null <<'EOF'\n")[1].split("\nEOF\n")[0]
    for line in (
        "Wants=network-online.target",
        "After=network-online.target",
        "Before=systemd-user-sessions.service",  # user@.service, so the bridge, comes after
        "Type=oneshot",
        "ExecStart=/usr/local/sbin/magma-licence-setup",
        "RemainAfterExit=yes",
        "TimeoutStartSec=120",
        "TimeoutStopSec=10",  # after a start timeout, SIGTERM then SIGKILL each wait this long
        "WantedBy=multi-user.target",
    ):
        assert line in unit.splitlines(), line
    assert "systemctl enable magma-licence.service" in step
    assert "if ! sudo systemctl start magma-licence.service; then" in step
    # without the script, Magma is installed and the log says what that means
    assert "no MAGMA_LICENCE_SETUP: Magma runs only where its licence file alone suffices" in step
    # opaque: the script is installed and run, never read, searched or parsed
    uses = [line.strip() for line in step.splitlines() if "$MAGMA_LICENCE_SETUP" in line]
    assert uses == ['if [ -n "$MAGMA_LICENCE_SETUP" ]; then', install], uses
    # the smoke test checks the unit where the image has it and that Magma computes, nothing else
    smoke = text.split("smoke test (workshop/ami/README.md)")[1]
    block = smoke.split('if [ -n "$MAGMA_TARBALL" ]; then\n')[1].split("\nfi\n")[0]
    commands = [line.strip() for line in block.splitlines() if not line.strip().startswith("#")]
    assert commands == [
        'if [ -n "$MAGMA_LICENCE_SETUP" ]; then'
        " check systemctl is-active magma-licence.service; fi",
        'if as_agent bash -c \'test "$(echo "print 2+2;" | timeout 120 magma -b 2>/dev/null'
        ' | tr -d "[:space:]")" = 4\'; then',
        'echo "ok   magma -b runs print 2+2"',
        "else",
        'echo "FAIL magma -b does not print 4 for print 2+2: is its licence accepted on this'
        ' host? (workshop/ami/README.md)"',
        "fail=1",
        "fi",
    ], commands
    # nothing Magma-related is in the repository besides the script
    ami_dir = BUILD_SH.parent
    assert not any("magma" in p.name.lower() for p in ami_dir.iterdir()), list(ami_dir.iterdir())
    gitignore = (ami_dir.parents[1] / ".gitignore").read_text()
    assert "workshop/ami/magma*" in gitignore and "*magmapassfile*" in gitignore


def magma_layout_fn() -> str:
    """The `magma_layout` function as defined in build.sh."""
    text = BUILD_SH.read_text()
    start = text.index("magma_layout() {")
    end = text.index("\n}\n", start) + 3
    return text[start:end]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_magma_layout_survives_pipefail_on_a_large_archive(tmp_path):
    """Codex round 1 on PR #56: `tar -tzf … | head -n1` got SIGPIPE on a large listing and, under
    `set -euo pipefail`, aborted the build. The listing is consumed whole; 5,002 entries here."""
    import tarfile

    nested = tmp_path / "nested.tar.gz"
    with tarfile.open(nested, "w:gz") as tar:
        for i in range(5000):
            info = tarfile.TarInfo(f"magma/libs/data/f{i:05d}")
            tar.addfile(info, io.BytesIO(b""))
        tar.addfile(tarfile.TarInfo("magma/magma.exe"), io.BytesIO(b""))
        tar.addfile(tarfile.TarInfo("magma/magma"), io.BytesIO(b""))
    flat = tmp_path / "flat.tar.gz"
    with tarfile.open(flat, "w:gz") as tar:
        for i in range(5000):
            tar.addfile(tarfile.TarInfo(f"libs/data/f{i:05d}"), io.BytesIO(b""))
        tar.addfile(tarfile.TarInfo("magma.exe"), io.BytesIO(b""))
    script = "set -euo pipefail\n" + magma_layout_fn() + '\nmagma_layout "$1"\n'
    for archive, expected in ((nested, "nested"), (flat, "flat")):
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", script, "bash", str(archive)],  # noqa: S607
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, res.stderr
        assert res.stdout.strip() == expected
    text = BUILD_SH.read_text()
    assert (
        'tar -tzf "$MAGMA_TARBALL" | head' not in text
        and "| grep -q" not in text.split("magma_layout()")[1].split("\n}\n")[0]
    )


def test_agent_home_is_only_read_as_agent():
    """Codex round 2 on PR #56: /home/agent is 0750 on Ubuntu 24.04, so a `test`, `grep` or `cat`
    of anything under it run as ubuntu fails, and under `set -euo pipefail` aborts the build."""
    readers = ("[ ", "test ", "grep ", "cat ", "jq ", "head ", "tail ")
    for line in joined_lines(BUILD_SH.read_text()):
        code = line.split("#", 1)[0]
        if ("$AGENT_HOME" in code or "$codexrc" in code) and any(r in code for r in readers):
            if "install -d" in code or "install -o" in code:
                continue  # writes as root, which can create anywhere
            assert "as_agent" in code or 'sudo -u "$AGENT"' in code, code.strip()


def test_sage_is_pinned():
    text = BUILD_SH.read_text()
    assert (
        'SAGE_VERSION="${SAGE_VERSION:-10.9}"' in text
        and 'SAGE_PYTHON="${SAGE_PYTHON:-3.12}"' in text
    )
    assert "'sage=$SAGE_VERSION' 'python=$SAGE_PYTHON'" in text


def test_pins_and_mcp_mirror_the_first_boot():
    """Drew's decisions on issue #36: the updaters off, the LMFDB server on both CLIs, with the same
    lines as the first-boot script (workshop/aws/aws_common.py), and checked by the smoke test."""
    text = BUILD_SH.read_text()
    assert 'data.setdefault("env", {})["DISABLE_AUTOUPDATER"] = "1"' in text
    assert 'data["disableClaudeAiConnectors"] = True' in text  # AMI v3 (issue #36)
    assert "/etc/claude-code/managed-settings.json" in text
    assert "if ! as_agent grep -q '^check_for_update_on_startup'" in text  # prepended, root key
    assert '\'\\n[mcp_servers.lmfdb]\\nurl = "%s"\\n\' "$LMFDB_MCP_URL"' in text
    assert 'mcp add --transport http --scope user lmfdb "$LMFDB_MCP_URL"' in text
    assert 'jq "del(.machineID, .userID)"' in text
    assert 'data["env"]["DISABLE_UPDATES"] = "1"' in text  # #1413; the doctor's lines are in
    assert '.env.DISABLE_UPDATES == \\"1\\""' in text  # test_ami_installers.py
    assert "mcp get lmfdb 2>/dev/null | grep -q '$LMFDB_MCP_URL'" in text


def test_smoke_checks_that_claude_code_keeps_its_transcripts():
    """#1811: both smoke tests read `cleanupPeriodDays`, whose default deletes a transcript, a
    topic's conversation, after 30 days."""
    import build_ami

    settings = "/etc/claude-code/managed-settings.json"
    check = f"""check bash -c 'jq -e ".cleanupPeriodDays == 3650" {settings}'"""
    text = BUILD_SH.read_text()
    assert check in text[text.index("# --- 13. smoke test") : text.index("# --- 14. housekeeping")]
    assert check in build_ami.SMOKE_SCRIPT.split('echo "SMOKE-RESULT $fail"')[0]


def test_smoke_checks_claude_codes_ca_list_and_the_store_agent_reads():
    """#882, criterion 1: both smoke tests check that the managed settings set
    CLAUDE_CODE_CERT_STORE=system, and that agent reads a certificate from the system store,
    without which Claude Code falls back to its bundled roots."""
    import build_ami

    text = BUILD_SH.read_text()
    smoke = text[text.index("# --- 13. smoke test") : text.index("# --- 14. housekeeping")]
    managed = "/etc/claude-code/managed-settings.json"
    assert (
        f"""check bash -c 'jq -e ".env.CLAUDE_CODE_CERT_STORE == \\"system\\"" {managed}'"""
        in smoke
    )
    assert 'check as_agent bash -c "$SYSTEM_STORE"' in smoke
    instance = build_ami.SMOKE_SCRIPT
    assert f"managed={managed}\n" in instance
    assert (
        """check bash -c "jq -e '.env.CLAUDE_CODE_CERT_STORE == \\"system\\"' $managed\""""
        in instance
    )
    assert 'check as_agent bash -c "$store"' in instance
    for script in (smoke, instance):  # the store's checks come before the result
        end = 'if [ "$fail" -ne 0 ]' if script is smoke else 'echo "SMOKE-RESULT $fail"'
        assert script.index("CLAUDE_CODE_CERT_STORE") < script.index(end)


def test_build_script_is_strict_and_non_interactive():
    text = BUILD_SH.read_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in text
    assert "DEBIAN_FRONTEND=noninteractive" in text
    assert "set -x" not in text
    assert "loginctl enable-linger" in text and "visudo -cf" in text
    assert BUILD_SH.stat().st_mode & 0o111, "build.sh must be executable"


def test_supplied_wheel_is_staged_for_the_agent_user():
    """`ZAB_WHEEL` under /home/ubuntu is unreadable by `agent` (0750 homes): it must be copied
    into an agent-readable place before `uv tool install` runs as `agent` (codex round 2)."""
    text = BUILD_SH.read_text()
    installs = [line for line in text.splitlines() if "tool install" in line]
    assert installs, "no uv tool install line"
    assert not any('--force "$ZAB_WHEEL"' in line for line in installs), "wheel passed to uv as is"
    assert any('--force "$staged/' in line for line in installs), "uv must install the staged copy"
    assert re.search(r'sudo install -o "\$AGENT" -g "\$AGENT" -m 0644 "\$ZAB_WHEEL"', text)
    staged = re.search(r"staged=\$\(mktemp -d [^)]*\)\n\s*chmod 0755 \"\$staged\"", text)
    assert staged, "the staging directory must be world-searchable"


def joined_lines(script: str) -> list[str]:
    return script.replace("\\\n", " ").splitlines()


def test_every_directory_under_agent_home_is_created_agent_owned():
    """`install -d` applies -o/-g only to the directories named on the command line and creates
    missing parents as root (coreutils), so each intermediate directory under ~agent must be
    named explicitly, and nothing else may create directories there as root (codex round 4)."""
    created: set[str] = set()
    for line in joined_lines(BUILD_SH.read_text()):
        code = line.split("#", 1)[0]
        paths = re.findall(r'"\$AGENT_HOME(/[^"]*)"', code)
        if "install -d" in code:
            dirs = [p for p in paths if p]
            if not dirs:
                continue  # a system directory (/etc/claude-code, /usr/local/…): root's is right
            assert '-o "$AGENT" -g "$AGENT"' in code, f"root-owned install -d: {code.strip()}"
            for d in dirs:
                parent = d.rsplit("/", 1)[0]
                assert parent == "" or parent in created, (
                    f"{d} would get a root-owned parent {parent}: name it first"
                )
                created.add(d)
        elif "mkdir" in code and paths:
            assert "as_agent" in code or 'sudo -u "$AGENT"' in code, code.strip()
    assert {"/.local", "/.local/bin", "/.config", "/.codex", "/.ssh", "/work"} <= created


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_build_script_parses():
    subprocess.run(["bash", "-n", str(BUILD_SH)], check=True)  # noqa: S603, S607 - syntax only


def test_housekeeping_runs_last_and_apt_is_non_interactive():
    """PM review on #56: the smoke test ran claude after the id scrub, putting the builder's ids
    back into the image; housekeeping is now the last step. apt waits for the lock, retries the
    index update, and gets DEBIAN_FRONTEND through sudo's environment reset."""
    text = BUILD_SH.read_text()
    assert text.index("smoke test (workshop/ami/README.md)") < text.index("housekeeping, last")
    assert text.index('jq "del(.machineID, .userID)"') > text.index(
        "smoke test (workshop/ami/README.md)"
    )
    assert text.count('jq "del(.machineID, .userID)"') == 1
    assert text.index("cloud-init clean --logs --machine-id") > text.index(
        "smoke test (workshop/ami/README.md)"
    )
    assert "cloud-init status --wait" in text
    assert (
        'APT="sudo env DEBIAN_FRONTEND=noninteractive apt-get -q -o DPkg::Lock::Timeout=600"'
        in text
    )
    assert "sudo apt-get" not in text
    assert "for attempt in 1 2 3" in text
    # the Magma driver must not point back at /opt/magma
    assert "grep -q '/opt/magma' /usr/local/magma/magma" in text
    # the Magma check runs as agent; image hygiene in the housekeeping
    assert 'if as_agent bash -c \'test "$(echo "print 2+2;" | timeout 120 magma -b' in text
    for needle in (  # conda's cache goes before the smoke test (#997, test_ami_footprint.py)
        "$APT clean",
        "journalctl --rotate --vacuum-time=1s",
        'uv" cache clean',
    ):
        assert needle in text, needle


# ------------------------------------------------------------------ AMI v2 (issue #36, Sat Oct 3)

FILES = BUILD_SH.parent / "files"


def install_lines(script: str) -> list[set[str]]:
    """The package sets of every `$APT install` command."""
    text = script.replace("\\\n", " ")
    sets = []
    for m in re.finditer(r"\$APT install[^\n]*", text):
        words = m.group(0).split()
        sets.append({w for w in words[words.index("install") + 1 :] if not w.startswith("-")})
    return sets


def test_latex_covers_the_pm_list():
    """PM's list, item 1: the TeX packages, biber and the tools, in a separate apt step."""
    tex = install_lines(BUILD_SH.read_text())[1]
    assert {
        "texlive-latex-extra",
        "texlive-science",
        "texlive-pictures",
        "texlive-publishers",
        "texlive-bibtex-extra",
        "texlive-fonts-recommended",
        "texlive-fonts-extra",
        "cm-super",
        "texlive-luatex",
        "texlive-xetex",
        "biber",
        "latexmk",
        "chktex",
        "latexdiff",
    } <= tex


def test_codex_comes_from_the_pinned_package_with_its_code_mode_host():
    """AMI v1 shipped Codex without codex-code-mode-host (`find | head -n1`; PM on #36)."""
    text = BUILD_SH.read_text()
    assert "head -n1)" not in text.split("# --- 5.", 1)[1].split("# --- 6.", 1)[0]
    assert re.search(r'CODEX_PKG_SHA256="\$\{CODEX_PKG_SHA256:-[0-9a-f]{64}\}"', text)
    assert 'fetch_checked "$CODEX_PKG_SHA256"' in text
    assert "codex-package-x86_64-unknown-linux-musl.tar.gz" in text
    assert (
        "bin/codex bin/codex-code-mode-host codex-package.json codex-path codex-resources" in text
    )
    assert 'ln -sfn "$CODEX_DIR/bin/codex" "$AGENT_HOME/.local/bin/codex"' in text
    assert 'check as_agent "$CODEX_DIR/bin/codex-code-mode-host" --help' in text
    # the hash the package was checked against, recorded beside it on that same path (#1062)
    install = text.split('fetch_checked "$CODEX_PKG_SHA256"', 1)[1].split("\nfi\n", 1)[0]
    assert '| sudo -u "$AGENT" tee "$CODEX_DIR/codex-package.sha256" >/dev/null' in install
    assert "#   CODEX_PKG_SHA256  sha256 of that release's package" in text


def codex_members_fn() -> str:
    """The `codex_members` function as defined in build.sh."""
    text = BUILD_SH.read_text()
    start = text.index("codex_members() {")
    return text[start : text.index("\n}\n", start) + 3]


#: The Codex package's core members, which build.sh always extracts (and tar then requires)
CODEX_CORE = ["bin/codex", "bin/codex-code-mode-host", "codex-package.json", "codex-path"]
CODEX_CORE += ["codex-resources"]


def codex_package(path: pathlib.Path, bins: list[str], manifest: str | None) -> pathlib.Path:
    """A package laid out like the release's: `bins` under bin/, rg, bwrap, the manifest."""
    import tarfile

    with tarfile.open(path, "w:gz") as tar:
        for name, data in [
            *((f"bin/{b}", b"\x7fELF") for b in bins),
            *([("codex-package.json", manifest.encode())] if manifest is not None else []),
            ("codex-path/rg", b"\x7fELF"),
            ("codex-resources/bwrap", b"\x7fELF"),
        ]:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
    return path


@pytest.mark.skipif(not (shutil.which("bash") and shutil.which("jq")), reason="needs bash, jq")
def test_codex_members_adds_the_bin_members_a_newer_package_has(tmp_path):
    """#1062, review round 1: 0.169.1's package ships bin/codex-exec-server, which its
    codex-package.json names ("execServer") and without which OpenAI's installer counts the
    package incomplete. build.sh extracts the core members as before, and with them the
    package's bin/codex-exec-server and every other bin/ entry its manifest names, where the
    archive has it: 0.157.1's package, which has neither, gives the core alone."""
    v157 = '{"version": "0.157.1", "entrypoint": "bin/codex", "pathDir": "codex-path"}'
    v169 = (
        '{"version": "0.169.1", "entrypoint": "bin/codex", "execServer": "bin/codex-exec-server"}'
    )
    named = (
        '{"entrypoint": "bin/codex", "x": {"helper": "bin/codex-helper"}, "gone": "bin/absent",'
        ' "odd": ["bin/a b", "bin/../x", "bin/$(id)", "bin/"], "other": "codex-path/rg"}'
    )
    host = ["codex", "codex-code-mode-host"]
    script = (
        "set -euo pipefail\n" + codex_members_fn() + '\nlist=$(codex_members "$1")\necho "$list"\n'
    )

    def members(bins: list[str], manifest: str | None) -> subprocess.CompletedProcess[str]:
        pkg = codex_package(tmp_path / "codex-package.tar.gz", bins, manifest)
        return subprocess.run(  # noqa: S603
            ["bash", "-c", script, "bash", str(pkg)],  # noqa: S607
            capture_output=True,
            text=True,
        )

    for bins, manifest, extra in (
        (host, v157, []),  # 0.157.1: as before
        ([*host, "codex-exec-server"], v169, ["bin/codex-exec-server"]),  # 0.169.1
        ([*host, "codex-exec-server"], v157, ["bin/codex-exec-server"]),  # unnamed, still taken
        (host, v169, []),  # named but not in the archive: tar is never asked for it
        ([*host, "codex-helper", "codex-other"], named, ["bin/codex-helper"]),  # nested, named
    ):
        res = members(bins, manifest)
        assert res.returncode == 0, res.stderr
        assert res.stdout.split() == CODEX_CORE + extra, (bins, manifest)
    # an unreadable manifest, or none, stops the build, even from the command substitution
    for manifest in ("{not json", None):
        res = members([*host, "codex-exec-server"], manifest)
        assert res.returncode != 0 and res.stdout == "", manifest
    text = BUILD_SH.read_text()
    step5 = text.split("# --- 5.", 1)[1].split("# --- 6.", 1)[0]
    assert 'codex_list=$(codex_members "$tmp/codex-package.tar.gz")' in step5
    assert 'mapfile -t codex_files <<<"$codex_list"' in step5
    assert 'tar -xzf "$tmp/codex-package.tar.gz" -C "$CODEX_DIR" "${codex_files[@]}"' in step5


def test_every_new_download_is_pinned():
    """elan, Go and rustup by sha256 through fetch_checked; git sources by full commit."""
    text = BUILD_SH.read_text()
    for name in ("ELAN_SHA256", "GO_SHA256", "RUSTUP_SHA256"):
        assert re.search(rf"^{name}=[0-9a-f]{{64}}", text, re.M), name
        assert f'fetch_checked "${name}"' in text, name
    for name in (
        "LANDRUN_COMMIT",
        "COMPARATOR_COMMIT",
        "LEAN4EXPORT_COMMIT",
        "NANODA_COMMIT",
        "LEAN_COMMIT",
        "MATHLIB_COMMIT",
    ):
        assert re.search(rf"^{name}=[0-9a-f]{{40}}$", text, re.M), name
    assert 'grep -q "commit $LEAN_COMMIT"' in text  # elan's toolchain download is unchecked
    # a tag can move (#1539): it must name Mathlib's pinned commit before the workspace is made
    # (Codex round 1 on #1541), and the checkout is held to it after
    tag = text.index("git ls-remote https://github.com/leanprover-community/mathlib4 \\\n")
    assert text.index("Mathlib's tag $MATHLIB_TAG is not $MATHLIB_COMMIT") > tag
    assert tag < text.index('lake "+$1" new workspace math')
    head = text.index('git -C ~/lean/workspace/.lake/packages/mathlib rev-parse HEAD)" = "$1"')
    assert text.index('lake "+$1" new workspace math') < head
    assert '_ "$MATHLIB_COMMIT" || { echo "Mathlib is not $MATHLIB_TAG' in text
    assert '"lean-lsp-mcp==$LEAN_LSP_MCP_VERSION"' in text


def pin_package_program() -> str:
    """build.sh's `PIN_PACKAGE`, the Python that points a Lake manifest's package at a commit."""
    m = re.search(r"^PIN_PACKAGE='(.*?)'$", BUILD_SH.read_text(), re.M | re.S)
    assert m, "PIN_PACKAGE"
    return m.group(1)


def test_lean4export_is_pinned_in_comparators_manifest_and_checked(tmp_path):
    """#1539: comparator's manifest names lean4export by a branch's commit (5a9a355, v4.35.0),
    and Lean v4.36.0 needs a lean4export of its own: build.sh writes LEAN4EXPORT_COMMIT into
    the manifest, which `lake build` checks out (a lakefile's `rev = "master"` would resolve
    again only at `lake update`), checks the checkout after the build, and records the pin and
    the toolchain in $LIB/LEAN4EXPORT, whose change rebuilds."""
    text = BUILD_SH.read_text()
    step = text.split("# --- 11.", 1)[1].split("# --- 11b.", 1)[0]
    assert '/usr/bin/python3 -c "$4" "$src/lake-manifest.json" lean4export "$3"' in step
    assert 'test "$(git -C .lake/packages/lean4export rev-parse HEAD)" = "$3"' in step
    assert '_ "$COMPARATOR_COMMIT" "$LEAN_TOOLCHAIN" "$LEAN4EXPORT_COMMIT" "$PIN_PACKAGE"' in step
    assert '!= "$LEAN4EXPORT_COMMIT $LEAN_TOOLCHAIN" ]' in step
    assert 'echo "$LEAN4EXPORT_COMMIT $LEAN_TOOLCHAIN" | sudo tee "$LIB/LEAN4EXPORT"' in step
    manifest = tmp_path / "lake-manifest.json"
    packages = [{"name": "lean4export", "rev": "5a9a355d", "inputRev": "master"}]
    manifest.write_text(json.dumps({"version": "1.3.0", "packages": packages}))
    run = [sys.executable, "-I", "-c", pin_package_program(), str(manifest)]
    subprocess.run([*run, "lean4export", "df81913e"], check=True)  # noqa: S603
    pinned = json.loads(manifest.read_text())["packages"][0]
    assert pinned == {"name": "lean4export", "rev": "df81913e", "inputRev": "master"}
    missing = subprocess.run([*run, "nanoda", "x"], capture_output=True, check=False)  # noqa: S603
    assert missing.returncode != 0  # no such package: the build stops


TAG_CHECK_PIN = "fc4f59e577feb1a4956671bc04ac18aaaf8cd842"
OTHER_COMMIT = "1" * 40
TAG_OBJECT = "2" * 40


@pytest.mark.skipif(shutil.which("bash") is None or shutil.which("awk") is None, reason="bash")
@pytest.mark.parametrize(
    ("listed", "passes"),
    [
        (f"{TAG_CHECK_PIN}\trefs/tags/v4.36.0\n", True),  # a lightweight tag
        (f"{TAG_OBJECT}\trefs/tags/v4.36.0\n{TAG_CHECK_PIN}\trefs/tags/v4.36.0^{{}}\n", True),
        (f"{TAG_CHECK_PIN}\trefs/tags/v4.36.0\n{OTHER_COMMIT}\trefs/tags/v4.36.0^{{}}\n", False),
        # Codex round 2 on #1541: ls-remote also lists a ref whose tail is the pattern
        (
            f"{OTHER_COMMIT}\trefs/tags/v4.36.0\n{TAG_CHECK_PIN}\trefs/tags/z/refs/tags/v4.36.0\n",
            False,
        ),
        (f"{TAG_CHECK_PIN}\trefs/tags/z/refs/tags/v4.36.0\n", False),
        ("", False),  # no such tag
    ],
    ids=["lightweight", "annotated", "peeled elsewhere", "decoy after", "decoy alone", "none"],
)
def test_mathlibs_tag_is_checked_by_its_exact_name(tmp_path, listed, passes):
    """build.sh's check before `lake new`, as written there, with a `git` that prints what
    `git ls-remote` would: only `refs/tags/<tag>` and its peeled `^{}` count, the peeled one
    first."""
    text = BUILD_SH.read_text()
    start = text.index("as_lean bash -c 'test \"$(git ls-remote")
    end = text.index('|| { echo "Mathlib\'s tag $MATHLIB_TAG is not $MATHLIB_COMMIT"', start)
    step = text[start:end].rstrip().removesuffix("\\").rstrip()
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "listed").write_text(listed)
    (fake / "git").write_text(f'#!/bin/sh\ncat "{fake / "listed"}"\n')
    (fake / "git").chmod(0o755)
    script = (
        f'as_lean() {{ env PATH="{fake}:/usr/bin:/bin" "$@"; }}\n'
        f"MATHLIB_TAG=v4.36.0 MATHLIB_COMMIT={TAG_CHECK_PIN}\n{step}\n"
    )
    run = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)  # noqa: S603, S607
    assert (run.returncode == 0) is passes, run.stderr


def test_comparator_runs_the_images_nanoda():
    """#1539: Lean v4.35 and later ship a `nanoda_bin` of their own, which `lake env` puts
    first on PATH (an `execve` trace on the development machine: without COMPARATOR_NANODA,
    comparator ran the toolchain's). comparator-run and build.sh's run of comparator's suite
    name the image's."""
    wrapper = (FILES / "bin" / "comparator-run").read_text()
    assert '-E COMPARATOR_NANODA="$LIB/nanoda_bin"' in wrapper
    step = BUILD_SH.read_text().split("# --- 11.", 1)[1].split("# --- 11b.", 1)[0]
    assert 'COMPARATOR_NANODA="$LIB/nanoda_bin" \\\n    bash -c \'cd ~/lean/.comparator-src' in step


def test_lean_tools_are_registered_with_both_agents():
    text = BUILD_SH.read_text()
    assert 'mcp add --scope user lean-lsp -- "$AGENT_HOME/.local/bin/lean-lsp-mcp"' in text
    assert "[mcp_servers.lean-lsp]\\ncommand" in text and "tool_timeout_sec = 900" in text
    assert "lake build Mathlib" in text  # the trace files comparator's sandbox cannot write


def test_the_image_carries_no_agent_plugin():
    """#1302 (Drew, Dec 6): the lean4-skills plugin is off the image, for both agents, with its
    pins; no other plugin or marketplace takes its place, and the instructions name none of its
    commands. lean-lsp-mcp stays (above)."""
    text = BUILD_SH.read_text()
    for gone in ("LEAN4_SKILLS", "cameronfreer"):
        assert gone not in text, gone
    assert not re.search(r"plugin (install|add)\b|marketplace add\b", text)  # no install command
    doc = (FILES / "agent-instructions.md").read_text()
    for gone in ("lean4-skills", "/lean4:", "$lean4", "Plugin `lean4`"):
        assert gone not in doc, gone


def no_plugins_probe() -> str:
    """build.sh's `NO_PLUGINS`, the script that checks the builder has no plugin left."""
    m = re.search(r"^NO_PLUGINS='(.*?)'$", BUILD_SH.read_text(), re.M | re.S)
    assert m, "NO_PLUGINS"
    return m.group(1)


#: `claude plugin list --json` on a fresh install of 2.1.337 (Dec 7), one of the five it lists:
#: built-in plugins only. The pin, 2.1.358, lists eight, each `…@builtin` too (#1939); 2.1.311
#: listed none, `[]` on an instance from #1306's check image
BUILTINS = '[{"id": "cc-plugin-agents-md@builtin", "enabled": true, "defaultEnabled": true}]'

#: A system Python without `tomllib` (before 3.11), as the probe would run on another base
NO_TOMLLIB = "#!/bin/bash\necho \"ModuleNotFoundError: No module named 'tomllib'\" >&2\nexit 1\n"


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("bash", "jq", "timeout")),
    reason="needs bash, jq, timeout",
)
def test_a_builder_with_a_plugin_left_stops(tmp_path):
    """Codex rounds 1 to 4 on #1306: a builder from an older workshop image (`--base-ami`) keeps
    the lean4 plugin it carried, and build.sh removes no plugin, so step 6 stops on any one
    trace of it, or of any other plugin installed for either agent, and when Claude's list or
    Codex's config can't be read, with the reason. A clean builder, Claude Code's own built-in
    plugins, an empty `[plugins]` table, a comment and a `codex plugin list` that fails or names
    lean4 other than as a plugin pass. A Claude list that exits non-zero stops, even an empty
    one (#1328). The probe runs the builder's system Python (3.12 on noble), here this test's
    own, which has `tomllib` too, and finds the jq and timeout the skip found (Codex round 5).
    The stop on Claude's failed list names its stderr's last line too, and leaves no temporary
    file (#1413, N6). A fake CLI is its output, None for none and exit 1, or (output, exit
    status[, stderr])."""
    text = BUILD_SH.read_text()
    step6 = text.split("# --- 6.", 1)[1].split("# --- 7.", 1)[0]
    guard = 'if ! as_agent bash -c "$NO_PLUGINS"; then'
    assert step6.count(guard) == 1
    stop_line = step6.split(guard, 1)[1].split("\nfi\n", 1)[0]
    assert "from a clean Ubuntu 24.04 image" in stop_line and "exit 1" in stop_line
    probe = no_plugins_probe()
    assert probe.count("/usr/bin/python3 -I") == 1
    probe = probe.replace("/usr/bin/python3 -I", '"$PROBE_PYTHON" -I')
    no_tomllib = tmp_path / "python3.10"
    no_tomllib.write_text(NO_TOMLLIB)
    no_tomllib.chmod(0o755)

    def stop(python: str = sys.executable, **traces) -> str:
        """The probe's reason to stop the build, or "" when the builder passes."""
        home, bin_, tmp = tmp_path / "home", tmp_path / "bin", tmp_path / "tmp"
        for path in (home, bin_, tmp):
            shutil.rmtree(path, ignore_errors=True)
        (home / ".codex").mkdir(parents=True)
        bin_.mkdir()
        tmp.mkdir()
        if "marketplace" in traces:
            (home / ".claude/plugins/marketplaces/lean4-skills").mkdir(parents=True)
        (home / ".codex/config.toml").write_text(traces.get("config", "[mcp_servers.lmfdb]\n"))
        for cli, fake in (("claude", traces.get("claude", "[]")), ("codex", traces.get("codex"))):
            fake = fake if isinstance(fake, tuple) else (fake, int(fake is None))
            out, status, err = (*fake, None)[:3]
            body = f"cat <<'EOF'\n{out}\nEOF\n" if out is not None else ""
            body += f"cat >&2 <<'EOF'\n{err}\nEOF\n" if err is not None else ""
            (bin_ / cli).write_text(f"#!/bin/bash\n{body}exit {status}\n")
            (bin_ / cli).chmod(0o755)
        env = {"HOME": str(home), "PATH": f"{bin_}:{os.environ['PATH']}", "PROBE_PYTHON": python}
        env["TMPDIR"] = str(tmp)
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", probe],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode in (0, 1), res.stderr
        assert (res.returncode == 1) == bool(res.stderr.strip()), res.stderr  # a reason iff found
        assert not list(tmp.iterdir())  # the list's stderr file goes, whatever the outcome
        return res.stderr.strip()

    assert not stop()  # a clean builder: the pin's list, `[]`
    assert not stop(claude=BUILTINS, codex="other")  # the CLI's own plugins
    assert not stop(claude=BUILTINS, codex=None)  # `codex plugin list` failing only adds nothing
    assert not stop(codex="proofs@market  tactics for lean4")  # not a lean4 plugin (#1306's N4)
    assert not stop(config="[mcp_servers.lmfdb]\n\n[plugins]\n")  # an empty table
    assert not stop(config="# lean4@lean4-skills was removed\n")  # a comment (Codex round 4)
    assert stop(marketplace="1")
    assert "lean4@lean4-skills" in stop(config='[plugins."lean4@lean4-skills"]\nenabled = true\n')
    assert stop(config='model = "x"\n\n[plugins."other@market"]\nenabled = true\n')
    assert stop(config='plugins."other@market".enabled = true\n')  # a dotted key at the root
    assert stop(config='[ "plugins" . "other@market" ]\nenabled = true\n')  # Codex round 3
    assert "TOMLDecodeError" in stop(config="[mcp_servers\n")  # not TOML, and why (N5)
    assert "No module named 'tomllib'" in stop(python=str(no_tomllib))  # another base (N5)
    assert stop(claude='[{"id": "lean4@lean4-skills", "enabled": true}]')
    assert stop(claude='[{"id": "other@market", "enabled": false}]')  # installed, even if off
    assert stop(claude=None)  # Claude's list fails
    assert stop(claude=("[]", 1)).endswith("exited 1")  # an empty list from a failed run (N3)
    # and why, its stderr's last line (#1393's review, N6)
    said = "Claude: claude plugin list --json exited 2: Error: settings unreadable"
    assert stop(claude=("", 2, "loading\nError: settings unreadable")) == said
    assert not stop(claude=("[]", 0, "a warning"))  # stderr alone stops nothing
    assert stop(claude="")  # no output, with any jq (Codex round 5)
    assert stop(claude="[] []")  # or more than one value
    assert stop(claude='{"plugins": []}')  # or isn't a list
    assert stop(claude='[{"name": "x"}]')  # or has an entry without an id
    assert stop(codex="lean4@lean4-skills  enabled")


def claude_pinned_probe() -> str:
    """build.sh's `CLAUDE_PINNED`, which checks that agent's claude is the pinned binary."""
    m = re.search(r"^CLAUDE_PINNED='(.*?)'$", BUILD_SH.read_text(), re.M | re.S)
    assert m, "CLAUDE_PINNED"
    return m.group(1)


def gnu_tools() -> bool:
    """bash, sha256sum and a readlink with `-z` (GNU coreutils), as on the builder (Codex round
    4 on #1393: a BSD readlink lacks it)."""
    if not all(shutil.which(tool) for tool in ("bash", "readlink", "sha256sum")):
        return False
    done = subprocess.run(["readlink", "-ez", "/"], capture_output=True, check=False)  # noqa: S607
    return done.returncode == 0 and done.stdout == b"/\0"


@pytest.mark.skipif(not gnu_tools(), reason="needs bash, sha256sum and GNU readlink")
def test_a_claude_binary_other_than_the_pin_stops_the_build(tmp_path):
    """#1328: step 6 checks the installed binary before anything runs it, and the smoke test
    again: ~/.local/bin/claude resolves to ~/.local/share/claude/versions/<version>, as the
    native installer and agent_clis.py lay it out, an executable regular file there, whose
    SHA-256 is the pin's. The same check, not an unchecked binary's `--version`, decides whether
    to install (Codex round 1 on #1393), and in the smoke test a mismatch stops it before claude
    runs (round 2). It runs with the system's bash and tools, not agent's (round 4). Since
    #1413 step 6 runs no installer: `test_step_6_installs_the_pin_and_runs_nothing_else`."""
    text = BUILD_SH.read_text()
    step6 = text.split("# --- 6.", 1)[1].split("# --- 7.", 1)[0]
    pinned = '"$CLAUDE_PINNED" _ "$CLAUDE_VERSION" \\\n    "$CLAUDE_SHA256"'
    system = "as_agent /usr/bin/env PATH=/usr/bin:/bin /bin/bash -c "
    assert f"claude_pinned() {{\n  {system}{pinned}\n}}\n" in step6
    assert text.count('"$CLAUDE_PINNED"') == 1  # through claude_pinned only
    reuse = "if ! claude_pinned 2>/dev/null; then"
    guard = "if ! claude_pinned; then"
    order = (reuse, 'fetch_checked "$CLAUDE_SHA256"', "install -T -m 0755", "ln -sfn")
    order += ('find "$CLAUDE_VERSIONS"', guard, '"$AGENT_HOME/.claude.json" <<', "/etc/claude-code")
    order += ("mcp get lmfdb", '"$NO_PLUGINS"')
    assert [step6.index(s) for s in order] == sorted(step6.index(s) for s in order)
    code = [ln for ln in step6.split(guard, 1)[0].splitlines() if not ln.startswith("#")]
    assert not [ln for ln in code if "--version" in ln]  # nothing runs claude before the check
    stop_line = step6.split(guard, 1)[1].split("\nfi\n", 1)[0]
    assert "--claude-sha256" in stop_line and "exit 1" in stop_line
    smoke = text[text.index("# --- 13. smoke test") : text.index("# --- 14. housekeeping")]
    assert smoke.count(guard) == 1 and smoke.index(guard) < smoke.index("claude --version")
    assert "exit 1" in smoke.split(guard, 1)[1].split("\nfi\n", 1)[0]
    probe = claude_pinned_probe()
    binary = b"the pinned build\n"
    pin = hashlib.sha256(binary).hexdigest()

    def stop(
        link: str | None, files: dict[str, bytes], elsewhere: bool = False, mode: int = 0o755
    ) -> str:
        """The probe's reason to stop, or "", for 2.1.311 pinned as `binary`; `elsewhere`, each
        version a link to a file outside the installer's directory."""
        home = tmp_path / "home"
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(tmp_path / "elsewhere", ignore_errors=True)
        versions = home / ".local/share/claude/versions"
        versions.mkdir(parents=True)
        (home / ".local/bin").mkdir()
        (tmp_path / "elsewhere").mkdir()
        for name, data in files.items():
            target = tmp_path / "elsewhere" / name if elsewhere else versions / name
            target.write_bytes(data)
            target.chmod(mode)
            if elsewhere:
                (versions / name).symlink_to(target)
        if link is not None:  # absolute, as the installer writes it
            (home / ".local/bin/claude").symlink_to(versions / link)
        env = {"HOME": str(home), "PATH": os.environ["PATH"]}
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", probe, "_", "2.1.311", pin],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode in (0, 1), res.stderr
        assert (res.returncode == 1) == bool(res.stderr.strip()), res.stderr  # a reason iff not
        return res.stderr.strip()

    assert not stop("2.1.311", {"2.1.311": binary})
    other = stop("2.1.311", {"2.1.311": b"another build\n"})  # the manifest's bytes, not the pin's
    assert f"not the pinned {pin}" in other
    assert "not versions/2.1.311" in stop("2.1.337", {"2.1.311": binary, "2.1.337": binary})
    assert "missing" in stop(None, {"2.1.311": binary})  # no link
    assert "missing" in stop("2.1.311", {})  # a link to nothing
    # the pinned bytes, but kept outside the installer's directory (Codex round 1 on #1393)
    assert "not versions/2.1.311" in stop("2.1.311", {"2.1.311": binary}, elsewhere=True)
    # the pinned bytes, but not executable: reinstalled, not reused (Codex round 2 on #1393)
    assert "is not executable" in stop("2.1.311", {"2.1.311": binary}, mode=0o644)
    # a link to a name with a trailing newline, beside the pinned file: the path is read whole,
    # so the probe looks at the file claude would run (Codex round 3 on #1393)
    other = {"2.1.311": binary, "2.1.311\n": b"another build\n"}
    assert "not versions/2.1.311" in stop("2.1.311\n", other)


def step6_install() -> str:
    """Step 6 of build.sh from its log line to the managed settings: the download, the layout,
    the gate and ~/.claude.json's keys (#1413), with build.sh's `fetch_checked` before it."""
    text = BUILD_SH.read_text()
    fetch = re.search(r"^fetch_checked\(\) \{.*?^\}$", text, re.M | re.S)
    assert fetch, "fetch_checked"
    step6 = text.split("# --- 6.", 1)[1].split("# --- 7.", 1)[0]
    start, end = step6.index('log "claude $CLAUDE_VERSION"'), step6.index("sudo install -d")
    return fetch.group(0) + "\n" + step6[start:end]


@pytest.mark.skipif(
    not (gnu_tools() and os.access("/usr/bin/python3", os.X_OK) and os.path.isdir("/usr/bin")),
    reason="needs bash, GNU coreutils and /usr/bin/python3, as on the builder",
)
def test_step_6_installs_the_pin_and_runs_nothing_else(tmp_path):
    """#1413: step 6 runs no installer and no release but the pin. It downloads the pin's own
    file, which `fetch_checked` checks against CLAUDE_SHA256 before anything reads it, then
    places it as the native installer and agent_clis.py lay it out and links it; the gate checks
    the placed file before claude first runs; and it writes the keys 2.1.311's `claude install`
    writes in ~/.claude.json. A builder at the pin downloads nothing, and keeps no other
    version (#1393's review, N4). The binaries here are programs that leave a mark when run:
    none may run, so the check can't move after a first run unnoticed, and the fake curl
    records every URL, so the installer's can't come back unnoticed. Here as_agent is the test's
    user, where build.sh's is `sudo -u agent`."""
    text = BUILD_SH.read_text()
    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith("#")]
    assert not [ln for ln in code if "claude.ai/install" in ln or "claude install" in ln]
    url = "https://downloads.claude.ai/claude-code-releases/2.1.311/linux-x64/claude"
    mark = tmp_path / "ran"

    def binary(name: str) -> bytes:  # a program that leaves `mark` when anything runs it
        return f"#!/bin/sh\necho {name} >> '{mark}'\necho '2.1.311 (Claude Code)'\n".encode()

    pinned = binary("pinned")
    pin = hashlib.sha256(pinned).hexdigest()
    script = "set -euo pipefail\nlog() { :; }\n"
    script += "as_agent() {\n"
    script += '  /usr/bin/env HOME="$AGENT_HOME" PATH="$AGENT_HOME/.local/bin:$PATH" "$@"\n}\n'
    script += step6_install()

    def run(
        served: bytes,
        home: dict[str, bytes | str | None],
        link: str | None = "2.1.311",
        launcher_dir: bool = False,
        share_link: bool = False,
        versions_loop: bool = False,
        outside_link: bool = False,
    ):
        """Step 6 on a home with `home`'s files under versions/ (None: a directory; a str: a
        link to that name) and ~/.local/bin/claude linked to `link` (or a directory), or with
        ~/.local/share/claude a link to `outside` (`share_link`), or versions/ a link to itself
        (`versions_loop`), or versions/2.1.311 a link to `outside-pin` (`outside_link`), where
        curl serves `served`; agent's own ~/.local/bin has programs named as the system's tools:
        its result, the URLs curl was asked for, and the home."""
        root = tmp_path / "run"
        shutil.rmtree(root, ignore_errors=True)
        agent, stubs = root / "home", root / "stubs"
        versions = agent / ".local/share/claude/versions"
        (agent / ".local/bin").mkdir(parents=True)  # as step 2 makes it
        (root / "tmp").mkdir()
        stubs.mkdir()
        if share_link:  # someone else's versions/, which the step must not touch
            (root / "outside/versions").mkdir(parents=True)
            (root / "outside/versions/keep").write_text("theirs\n")
            (agent / ".local/share").mkdir()
            (agent / ".local/share/claude").symlink_to(root / "outside")
        if versions_loop:
            versions.parent.mkdir(parents=True)
            versions.symlink_to("versions")
        for name, data in home.items():
            if name == ".claude.json":
                (agent / name).write_bytes(data or b"")
            elif data is None:
                (versions / name).mkdir(parents=True)
            elif isinstance(data, str):
                (versions / name).symlink_to(data)
            else:
                versions.mkdir(parents=True, exist_ok=True)
                (versions / name).write_bytes(data)
                (versions / name).chmod(0o755)
        if link is not None:
            (agent / ".local/bin/claude").symlink_to(versions / link)
        if outside_link:
            (root / "outside-pin").write_text("theirs\n")
            versions.mkdir(parents=True)
            (versions / "2.1.311").symlink_to(root / "outside-pin")
        for tool in ("env", "bash", "readlink", "sha256sum", "mkdir", "install", "ln", "find",
                     "rm", "python3"):  # fmt: skip
            planted = agent / ".local/bin" / tool
            planted.write_text(f"#!/bin/sh\necho planted {tool} >> '{mark}'\nexit 1\n")
            planted.chmod(0o755)
        if launcher_dir:
            (agent / ".local/bin/claude").mkdir()
        (root / "served").write_bytes(served)
        curl = stubs / "curl"  # records its arguments; serves `served` to `-o`, else an installer
        curl.write_text(
            '#!/bin/bash\nprintf "%s\\n" "$@" >> "$CURL_LOG"\nout=\n'
            'while [ $# -gt 0 ]; do [ "$1" = -o ] && out=$2; shift; done\n'
            f'if [ -n "$out" ]; then cat "{root}/served" > "$out"; else echo "echo installer'
            f" >> '{mark}'\"; fi\n"
        )
        curl.chmod(0o755)
        env = {
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "SCRATCH": str(root / "tmp"),
            "AGENT_HOME": str(agent),
            "CLAUDE_VERSION": "2.1.311",
            "CLAUDE_SHA256": pin,
            "CURL_LOG": str(root / "curl.log"),
        }
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", script],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        log = root / "curl.log"
        asked = [ln for ln in (log.read_text() if log.exists() else "").splitlines() if "://" in ln]
        assert not mark.exists(), mark.read_text()  # nothing ran a Claude binary, or an installer
        return res, asked, agent

    keys = {"installMethod": "native", "autoUpdates": False, "autoUpdatesProtectedForNative": True}
    # a clean builder: the pin's file, downloaded and checked, placed and linked
    res, asked, agent = run(pinned, {}, link=None)
    assert res.returncode == 0, res.stderr
    assert asked == [url]
    placed = agent / ".local/share/claude/versions/2.1.311"
    assert os.readlink(agent / ".local/bin/claude") == str(placed)  # absolute, as the installer's
    assert placed.read_bytes() == pinned and stat_mode(placed) == 0o755
    assert json.loads((agent / ".claude.json").read_text()) == keys
    assert not list((tmp_path / "run/tmp").iterdir())  # the download's directory goes
    # another file served: refused with both digests, before anything is placed
    other = binary("other")
    res, asked, agent = run(other, {}, link=None)
    assert res.returncode == 1 and asked == [url]
    assert f"SHA-256 {hashlib.sha256(other).hexdigest()}, expected {pin}" in res.stderr
    assert not (agent / ".local/share").exists() and not os.path.lexists(
        agent / ".local/bin/claude"
    )
    # a builder at the pin (a rerun, or `--base-ami`): nothing downloaded, the older image's
    # version and an installer's leftover removed, ~/.claude.json's other keys kept
    old = {"2.1.311": pinned, "2.1.283": binary("old"), "2.1.311.tmp.1.2.3": b"x", "2.1.200": None}
    old[".claude.json"] = b'{"mcpServers": {"lmfdb": {}}, "installMethod": "unknown"}'
    res, asked, agent = run(b"", old)
    assert res.returncode == 0 and not asked, res.stderr
    assert sorted(p.name for p in (agent / ".local/share/claude/versions").iterdir()) == ["2.1.311"]
    assert json.loads((agent / ".claude.json").read_text()) == {"mcpServers": {"lmfdb": {}}, **keys}
    # the pin's path holding other bytes, linked: downloaded again and replaced, never run
    res, asked, agent = run(pinned, {"2.1.311": binary("republished")})
    assert res.returncode == 0 and asked == [url], res.stderr
    assert (agent / ".local/share/claude/versions/2.1.311").read_bytes() == pinned
    # a ~/.claude.json that isn't a JSON object stops the build
    res, _asked, _agent = run(b"", {"2.1.311": pinned, ".claude.json": b"[]"})
    assert res.returncode == 1 and "AttributeError" in res.stderr
    # a launcher the link can't replace, a directory: the step stops, nothing written
    res, asked, agent = run(pinned, {}, link=None, launcher_dir=True)
    assert res.returncode == 1 and "cannot overwrite directory" in res.stderr
    assert not (agent / ".claude.json").exists()
    # versions/ reached through a link: nothing written or removed there (Codex round 1 on #1432)
    res, asked, agent = run(pinned, {}, link=None, share_link=True)
    assert res.returncode == 1, res.stderr
    assert "/.local/share/claude is a link or not a directory, on the way" in res.stderr
    outside = tmp_path / "run/outside/versions"
    assert [p.name for p in outside.iterdir()] == ["keep"]
    assert not os.path.lexists(agent / ".local/bin/claude")
    # ... or versions/ a link loop, which `readlink -m` passes (Codex round 3 on #1432)
    res, asked, agent = run(pinned, {}, link=None, versions_loop=True)
    assert res.returncode == 1, res.stderr
    assert "/claude/versions is a link or not a directory, on the way" in res.stderr
    # versions/<pin> a link to a file elsewhere: the link is replaced, the file never written
    res, asked, agent = run(pinned, {}, outside_link=True)
    assert res.returncode == 0 and asked == [url], res.stderr
    assert placed.read_bytes() == pinned and not placed.is_symlink()
    assert (tmp_path / "run/outside-pin").read_text() == "theirs\n"
    # a launcher through another entry of versions/: linked directly, then the entry pruned
    res, asked, agent = run(b"", {"2.1.311": pinned, "current": "2.1.311"}, link="current")
    assert res.returncode == 0 and not asked, res.stderr
    assert os.readlink(agent / ".local/bin/claude") == str(placed)
    assert [p.name for p in (agent / ".local/share/claude/versions").iterdir()] == ["2.1.311"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_step_6_takes_only_a_version_and_a_sha256():
    """#1413: step 6 puts CLAUDE_VERSION in its URL and in the paths it removes beside, so the
    build refuses anything but X.Y.Z, and a CLAUDE_SHA256 that isn't one, before step 1."""
    text = BUILD_SH.read_text()
    start = text.index('if ! [[ "$CLAUDE_VERSION" =~')
    check = text[start : text.index("\nfi\n", start) + 4]
    assert start < text.index("# --- 1.")

    def refused(version: str, digest: str = "a" * 64) -> bool:
        env = {"PATH": os.environ["PATH"], "CLAUDE_VERSION": version, "CLAUDE_SHA256": digest}
        res = subprocess.run(  # noqa: S603
            ["bash", "-c", check],  # noqa: S607
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return res.returncode == 1 and "CLAUDE_VERSION must be" in res.stderr

    assert not refused("2.1.311")
    for version in ("../x", "2.1.311/../..", "2.1", "latest", "2.1.311-rc1", "", "2.1.311\n"):
        assert refused(version), version
    assert refused("2.1.311", "A" * 64) and refused("2.1.311", "a" * 63)


def stat_mode(path: pathlib.Path) -> int:
    return path.stat().st_mode & 0o7777


def test_agent_instructions_are_installed_for_both_agents_and_say_how_to_share():
    text = BUILD_SH.read_text()
    assert '"$FILES/agent-instructions.md" "$AGENT_HOME/.claude/CLAUDE.md"' in text
    assert '"$FILES/agent-instructions.md" "$AGENT_HOME/.codex/AGENTS.md"' in text
    doc = (FILES / "agent-instructions.md").read_text()
    for needle in ("PDF", "PNG", "SVG", "~/lean/workspace", "comparator-run"):
        assert needle in doc, needle
    # the tools themselves (latexmk, the lmfdb server, …) come from the VM's list at rollout
    # (#475; tests/workshop/test_tools_list.py)
    assert doc.count("\n<!-- zab:tools -->\n") == 1
    # since the file server, HTML and SVG open in the browser (PM on issue #36, Mon 19:00);
    # push_config installs this text on the VMs, the AMI's copy is only the starting point
    assert "the workshop's file server" in doc and "only as downloads" not in doc


def test_agent_instructions_send_agents_to_zab_history_and_leave_lean_servers_to_zab():
    """Issues #248 and #249: other topics through `zab history`, never the bridge's zuliprc.
    Lean servers: zab stops Codex's after 30 idle minutes in any directory (SPEC §7.12), so the
    agents stop none themselves: a topic's two agents, and ~/lean/workspace's topics, can't
    tell their servers apart (the plan on #249, Oct 25). Never `lean-lsp-mcp` or a build."""
    doc = " ".join((FILES / "agent-instructions.md").read_text().split())
    for needle in (
        "zab history --list-topics --match",
        "zab history --channel",
        "Never read `~/.config/zab/*.zuliprc` or call the Zulip API directly",
        "A Lean server is one `lake serve` and every process under it",
        "Claude's exit when its turn ends.",
        "zab stops each one that has been idle for 30 minutes, wherever it runs "
        "(`~/lean/workspace` included)",
        "the next Lean tool call starts a fresh one",
        "don't stop Lean servers yourself",
        "Never stop `lean-lsp-mcp`",
        "a build (`lake build`, `lake env lean`)",
        "`free -g`",
        "`!restart codex`",
    ):
        assert needle in doc, needle
    # the manual procedure of #253 is gone: it covered only the topic's own worktree
    for gone in ("kill <pid>", "/proc/<pid>/stat", "--forest", "stop your idle servers"):
        assert gone not in doc, gone


def test_shipped_files_exist_and_the_wrapper_is_executable():
    wrapper = FILES / "bin" / "comparator-run"
    assert wrapper.stat().st_mode & 0o111
    assert "RestrictAddressFamilies=~AF_UNIX" in wrapper.read_text()
    for name in ("smoke.tex", "smoke.bib", "Smoke.lean"):
        assert (FILES / "smoke" / name).is_file()
    project = FILES / "smoke" / "comparator"
    toolchain = re.search(r"^LEAN_TOOLCHAIN=(\S+)$", BUILD_SH.read_text(), re.M).group(1)
    assert (project / "lean-toolchain").read_text().strip() == toolchain  # comparator's (#1539)
    assert "sorry" in (project / "Challenge.lean").read_text()
    assert "sorry" not in (project / "Solution.lean").read_text()


def test_smoke_covers_the_v2_additions():
    smoke = BUILD_SH.read_text().split("smoke test (workshop/ami/README.md)", 1)[1]
    for needle in (
        'codex-code-mode-host" --help',
        "cd ~ && $AGENT_HOME/.local/bin/claude mcp get lean-lsp",  # `/` isn't trusted
        "latexmk -pdf",
        "Smoke.lean) && grep -qx 1024",  # lean's own exit status counts
        "comparator-run config.json",
        "command -v python3",
        "bash -lc 'command -v lean",  # the participant's login shell, not a supplied PATH
    ):
        assert needle in smoke, needle
    assert '"\\.elan/bin" ~/"$1"' in BUILD_SH.read_text()  # ~/.profile and ~/.bashrc


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_comparator_wrapper_parses():
    subprocess.run(["bash", "-n", str(FILES / "bin" / "comparator-run")], check=True)  # noqa: S603, S607


def test_the_ami_shares_one_mathlib_and_smoke_tests_it():
    """Issue #205: lean-project installed, the workspace's packages shared right after they
    are built, and the smoke test checks a project through them."""
    text = BUILD_SH.read_text()
    install = 'sudo install -m 0755 "$FILES/bin/lean-project" /usr/local/bin/lean-project'
    share = 'lean-project --install "$AGENT_HOME/lean/workspace"'
    assert text.index("lake build Mathlib") < text.index(install) < text.index(share)
    assert "check as_lean lean-project --check --comparator --max-seconds 120" in text
    assert (FILES / "bin" / "lean-project").stat().st_mode & 0o111


def test_agent_instructions_use_the_shared_mathlib():
    """Issue #205: scratch in ~/lean/workspace, projects through lean-project, narrow imports,
    none of the commands that fail or stall on the shared copy, and the plugin's per-worktree
    cache advice overridden where the plugin is installed: the VMs from the images through the
    Nov 18 one keep it, and get this text at every rollout (#1328, workshop/ami/README.md)."""
    doc = (FILES / "agent-instructions.md").read_text()
    for needle in (
        "~/lean/workspace",
        "`lean-project DIR`",
        "lean-project --repair DIR",
        "Before the first `lake` command in",  # whether or not the hook linked it (codex, #261)
        "`(commit that)`",  # the end of --repair's line where it corrected a name (#1676)
        "Import narrowly",
        "`lake update`, `lake cache get`",
        "`lake exe cache get` or `lake clean`",
        "If the lean4 plugin is installed, its advice to prime a cache",
        "ask the participant",
        "With their OK, `rm .lake/packages`",  # the private copy, as DECISIONS says (#246)
    ):
        assert needle in doc, needle
    assert '(commit that)"' in (FILES / "bin" / "lean-project").read_text()
    assert "unpacks its own copy" not in doc  # the per-project Mathlib advice of #224 is gone


def run_pari_data_step(
    tmp_path: pathlib.Path, *, copy: str = "dir", tamper: str = "", site: bool = False
):
    """Step 3's data packages under bash: build.sh's fetch_checked, with curl failing (PARI's site
    out of reach) or, with `site`, serving the pinned files, and `sudo` recorded; two small
    packages pinned by their sha256, the release's copy as a directory, an empty directory, a
    tarball or none. (exit code, stderr, sudo lines, curl lines)."""
    text = BUILD_SH.read_text()
    fetch = text[
        text.index("fetch_checked() {") : text.index("\n}\n", text.index("fetch_checked() {")) + 3
    ]
    step = text[text.index("sudo install -d -m 0755 /usr/local/share/pari") :]
    end = '[ -z "$pari_data" ] || [ "$pari_data" = "$PARI_DATA" ] || rm -rf "$pari_data"'
    step = step[: step.index(end) + len(end)] + "\n"
    tmp_path.mkdir(parents=True, exist_ok=True)
    data, calls, curls = tmp_path / "data", tmp_path / "sudo", tmp_path / "curl"
    data.mkdir()
    packages = {f"zab945{n}": f"package {n}".encode() for n in ("a", "b")}
    for name, body in packages.items():
        (data / f"{name}.tgz").write_bytes(body)
    pins = " ".join(f"[{n}]={hashlib.sha256(b).hexdigest()}" for n, b in packages.items())
    if tamper:
        (data / f"{tamper}.tgz").write_bytes(b"another")
    if copy == "empty":
        for name in packages:
            (data / f"{name}.tgz").unlink()
    source = {"dir": str(data), "empty": str(data), "none": ""}.get(
        copy, str(tmp_path / "pari-data.tar")
    )
    if copy == "tar":
        tar = ["tar", "-cf", source, "-C", str(data), *(f"{n}.tgz" for n in packages)]
        subprocess.run(tar, check=True)  # noqa: S603 - an argument list
    stubs = (
        "set -euo pipefail\n"
        f'sudo() {{ printf "%s\\n" "$*" >> {calls}; }}\n'
        f'curl() {{ printf "%s\\n" "$*" >> {curls}; [ -n "{"1" if site else ""}" ] || return 22\n'
        "  local url=${*: -3:1} dest=${*: -1}\n"  # `… "$url" -o "$dest"`
        "  case $url in\n"
        + "".join(
            f"    */{n}.tgz) printf '%s' '{b.decode()}' > \"$dest\" ;;\n"
            for n, b in packages.items()
        )
        + "  esac\n}\n"
        f"declare -A PARI_DATA_SHA256=({pins})\nPARI_URL=https://pari.invalid\nPARI_DATA={source}\n"
    )
    run = subprocess.run(  # noqa: S603 - build.sh's own step
        ["bash", "-c", stubs + fetch + step],  # noqa: S607
        env={"PATH": "/usr/bin:/bin", "SCRATCH": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    lines = lambda p: p.read_text().splitlines() if p.exists() else []  # noqa: E731
    return run.returncode, run.stderr, lines(calls), lines(curls)


@pytest.mark.parametrize("copy", ["dir", "tar"])
def test_the_releases_copy_of_the_pari_data_needs_no_download(tmp_path, copy):
    """#945: the release's copy of each data package (PARI_DATA) is where fetch_checked looks
    first; matching its pin, nothing is downloaded from PARI's site."""
    code, err, sudo, curl = run_pari_data_step(tmp_path / copy, copy=copy)
    assert code == 0, err
    assert curl == []
    assert len([s for s in sudo if s.startswith("tar -xzf ")]) == 2


def test_a_pari_data_copy_that_isnt_pinned_falls_back_to_paris_site(tmp_path):
    code, err, _sudo, curl = run_pari_data_step(tmp_path / "t", tamper="zab945b")
    assert code == 1 and "checksum mismatch or download failed" in err
    assert [c for c in curl if "zab945b.tgz" in c] and not [c for c in curl if "zab945a" in c]
    code, err, _sudo, curl = run_pari_data_step(tmp_path / "n", copy="none")  # no copy at all
    assert code == 1 and [c for c in curl if "zab945a.tgz" in c]


def test_an_empty_pari_data_directory_falls_back_to_paris_site(tmp_path):
    """Codex round 1 on #952: a PARI_DATA directory with no packages in it isn't an error; each
    package comes from PARI's site, checked against its pin, and the directory is left as it was."""
    code, err, sudo, curl = run_pari_data_step(tmp_path / "e", copy="empty", site=True)
    assert code == 0, err
    assert len([c for c in curl if ".tgz" in c]) == 2
    assert len([s for s in sudo if s.startswith("tar -xzf ")]) == 2
    assert (tmp_path / "e" / "data").is_dir()  # never removed: it isn't the step's own
    code, err, _sudo, _curl = run_pari_data_step(tmp_path / "f", copy="empty")  # site down too
    assert code == 1 and "checksum mismatch or download failed" in err and "cp:" not in err
