"""The image's Lean, beside test_ami.py's checks (#1542): build.sh fetches Mathlib by its commit
and leaves a workspace that names the tag; the image's README and lean-project's docstring name
the version build.sh pins; comparator-run names its unit (#1446)."""

from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

AMI = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "ami"
BUILD = (AMI / "build.sh").read_text()

#: Lake as the step needs it, and as v4.36.0's behaves: `new … --offline` writes the project and
#: fetches nothing; without --offline, and at `update`, it fetches the lakefile's `rev`, which goes
#: into the manifest as `inputRev`. `fetched` records it; `exit` is `update`'s status, the hook's.
#: As in the real manifest, Mathlib's dependency Cli has the tag as its own `inputRev`.
LAKE = """#!/bin/bash
fetch() {
  [ ! -e "$LOG/no-network" ] || exit 1
  rev=$(sed -n 's/^rev = "\\(.*\\)"$/\\1/p' lakefile.toml); echo "$rev" >> "$LOG/fetched"
  mkdir -p .lake/packages/mathlib
  printf '{"packages":\\n [{"rev": "%s",\\n   "name": "mathlib",\\n   "inputRev": "%s"},\\n' \\
    "$COMMIT" "$rev" > lake-manifest.json
  printf '  {"rev": "0",\\n   "name": "Cli",\\n   "inputRev": "%s"}]}\\n' \\
    "$TAG" >> lake-manifest.json
  exit "$(cat "$LOG/exit")"
}
case "$1 $2" in
  "+leanprover/lean4:$TAG new") mkdir "$3"; cd "$3"
    printf '[[require]]\\nname = "mathlib"\\nrev = "%s"\\n' "$WROTE" > lakefile.toml
    [ "$5" = --offline ] || fetch ;;
  "update --keep-toolchain") fetch ;;
  *) echo "lake $*" >&2; exit 9 ;;
esac
"""


def pin(name: str) -> str:
    (found,) = re.findall(rf"^{name}=(\S+)$", BUILD, re.M)
    return found


@pytest.fixture
def step(tmp_path):
    """Step 10's workspace, from Lake's fetch through the checks of the tag and the commit, with
    the stand-in Lake and a git whose checkout is at `head`: (result, revs fetched, workspace)."""
    if not shutil.which("bash"):
        pytest.skip("needs bash")
    start = BUILD.index("as_lean bash -c 'set -e; mkdir -p ~/lean; cd ~/lean\n")
    last = 'echo "Mathlib is not $MATHLIB_TAG ($MATHLIB_COMMIT)" >&2; exit 1; }\n'
    text = BUILD[start : BUILD.index(last, start) + len(last)]
    bin_, home = tmp_path / "bin", tmp_path / "home"
    bin_.mkdir()
    home.mkdir()
    tag, commit = pin("MATHLIB_TAG"), pin("MATHLIB_COMMIT")

    def run(*, update_exit: int = 0, head: str = commit, wrote: str = tag, network: bool = True):
        (tmp_path / "exit").write_text(str(update_exit))
        if not network:
            (tmp_path / "no-network").touch()
        for name, script in (("lake", LAKE), ("git", f"#!/bin/sh\necho {head}\n")):
            (bin_ / name).write_text(script)
            (bin_ / name).chmod(0o755)
        script = (
            f'set -euo pipefail\nas_lean() {{ env HOME={home} PATH={bin_}:/usr/bin:/bin "$@"; }}\n'
        )
        script += (
            f"LEAN_TOOLCHAIN={pin('LEAN_TOOLCHAIN')} MATHLIB_TAG={tag} MATHLIB_COMMIT={commit}\n"
        )
        env = {"PATH": "/usr/bin:/bin", "LOG": str(tmp_path), "TAG": tag, "COMMIT": commit}
        done = subprocess.run(  # noqa: S603
            ["bash", "-c", script + text],  # noqa: S607
            env={**env, "WROTE": wrote},
            capture_output=True,
            text=True,
            check=False,
        )
        log = tmp_path / "fetched"
        return done, log.read_text().split() if log.exists() else [], home / "lean" / "workspace"

    return run


@pytest.mark.parametrize("update_exit", [0, 1], ids=["", "the cache's mirror fails"])
def test_mathlib_is_fetched_by_its_commit_and_named_by_its_tag(step, update_exit):
    """#1542, item 7: Lake runs what it fetches at once, so it fetches the pinned commit, never
    the tag, which could have moved since the build checked it; the lakefile and the manifest
    then name the tag, as `lake new … math` leaves them. A second run fetches nothing."""
    tag, commit = pin("MATHLIB_TAG"), pin("MATHLIB_COMMIT")
    done, fetched, ws = step(update_exit=update_exit)
    assert done.returncode == 0, done.stderr
    assert fetched == [commit]
    assert re.findall(r"^rev = (.*)$", (ws / "lakefile.toml").read_text(), re.M) == [f'"{tag}"']
    mathlib, _cli = json.loads((ws / "lake-manifest.json").read_text())["packages"]
    assert mathlib == {"rev": commit, "name": "mathlib", "inputRev": tag}
    done, fetched, _ws = step()
    assert done.returncode == 0 and fetched == [commit], done.stderr


def test_a_rerun_after_a_build_cut_off_in_the_fetch_puts_the_tag_back(step):
    """Codex on #1697: cut off in the post-update hook, the lakefile and the manifest name the
    commit; a rerun on the same builder names the tag again, and fetches nothing more."""
    tag, commit = pin("MATHLIB_TAG"), pin("MATHLIB_COMMIT")
    _done, _fetched, ws = step()
    done_files = {name: (ws / name).read_text() for name in ("lakefile.toml", "lake-manifest.json")}
    for name, key in (("lakefile.toml", "rev = "), ("lake-manifest.json", '"inputRev": ')):
        cut = done_files[name].replace(f'{key}"{tag}"', f'{key}"{commit}"', 1)
        assert cut != done_files[name]
        (ws / name).write_text(cut)
    done, fetched, _ws = step()
    assert done.returncode == 0 and fetched == [commit], done.stderr
    assert {name: (ws / name).read_text() for name in done_files} == done_files


def test_a_workspace_that_isnt_the_pins_stops_the_build(step, tmp_path):
    """A lakefile without the tag's line (another Lake's template) stops before any fetch; a fetch
    that fails leaves no manifest, and stops; so do a checkout at another commit, a manifest
    whose Mathlib has no `inputRev`, or another than the tag, whatever Cli's says, or that names
    Mathlib twice, and a lakefile at another tag beside a good manifest (#1697's review, N1)."""
    done, fetched, ws = step(wrote="v4.99.0")
    assert done.returncode == 1 and "lake new wrote no rev" in done.stderr and not fetched
    shutil.rmtree(ws)
    done, fetched, ws = step(network=False)
    assert done.returncode == 1 and not fetched
    shutil.rmtree(ws)
    (tmp_path / "no-network").unlink()
    done, _fetched, ws = step(head="1" * 40)
    assert done.returncode == 1 and "Mathlib is not" in done.stderr
    manifest = ws / "lake-manifest.json"
    data = json.loads(manifest.read_text())
    mathlib, cli = data["packages"]
    unnamed = {k: v for k, v in mathlib.items() if k != "inputRev"}
    for bad in ([unnamed], [{**mathlib, "inputRev": "v4.99.0"}], [mathlib, mathlib]):
        manifest.write_text(json.dumps({"packages": [*bad, cli]}))
        done, _fetched, _ws = step()
        assert done.returncode == 1 and "does not pin Mathlib" in done.stderr
    manifest.write_text(json.dumps(data))
    assert step()[0].returncode == 0
    lakefile = ws / "lakefile.toml"
    lakefile.write_text(lakefile.read_text().replace(f'"{pin("MATHLIB_TAG")}"', '"v4.99.0"'))
    done, _fetched, _ws = step()
    assert done.returncode == 1 and "does not pin Mathlib" in done.stderr


def test_the_readme_and_lean_projects_docstring_name_the_pinned_lean():
    """#1542, item 9: with build.sh's pins moved alone, the image's README and the example in
    lean-project's docstring would name the last image's Lean."""
    tag = pin("MATHLIB_TAG")
    assert pin("LEAN_TOOLCHAIN") == f"leanprover/lean4:{tag}"
    readme = " ".join((AMI / "README.md").read_text().split())
    version = r"`?(v\d+\.\d+\.\d+)`?"
    for sentence in (
        rf"Lean {version} with a ready Mathlib workspace",
        rf"elan, Lean {version}, and `~/lean/workspace`",
        rf"a Lake project on Mathlib's tag {version} with its cache built",
        rf"`AF_UNIX`, for Lean {version} projects only",
    ):
        assert re.findall(sentence, readme) == [tag], sentence
    tool = (AMI / "files" / "bin" / "lean-project").read_text()
    assert re.findall(rf"from `lean-toolchain`, such as {version}\)", tool) == [tag]


@pytest.mark.skipif(
    not (shutil.which("bash") and pathlib.Path("/proc/sys/kernel/random/uuid").exists()),
    reason="needs bash and Linux's /proc",
)
def test_comparator_run_names_its_unit_anew_each_time(tmp_path):
    """#1446, N3 after #1650: a name systemd-run chooses can be one another unit of the user still
    holds, and is then refused. The command it runs is as before."""
    for name, script in (("systemd-run", 'printf "%s\\n" "$@"'), ("lake", ":")):
        (tmp_path / name).write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / name).chmod(0o755)
    (tmp_path / "config.json").write_text("{}")
    wrapper = AMI / "files" / "bin" / "comparator-run"
    units = []
    for _ in range(2):
        said = subprocess.run(  # noqa: S603
            ["bash", str(wrapper)],  # noqa: S607
            cwd=tmp_path,
            env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path)},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
        units += [arg for arg in said if arg.startswith("--unit=")]
        assert said.index(units[-1]) < said.index("--")
        assert said[-4:] == ["lake", "env", "/usr/local/lib/comparator/comparator", "config.json"]
    assert len(set(units)) == 2
    assert all(re.fullmatch(r"--unit=comparator-[0-9a-f-]{36}", unit) for unit in units), units
