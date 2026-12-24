"""#1539: every VM is told the Lean version it has, whatever release is rolled out to it.

A rollout sends every VM the same text (`workshop/ami/files/agent-instructions.md`), whatever
its image, so that text names no Lean or Mathlib version: the version comes from the VM. The
instructions' tools section is the VM's own list, `/etc/zab/tools.json`, the one `!tools`
shows: an image's own list, written when it was built from that build's `tools.toml`, which a
rollout never replaces, or, on an image built before those lists (the Oct 9 one), which has no
`tools.toml`, the rollout's `tools-nt-agents-2026-v3.json`, whose Lean entries are v4.34.1, as
those images are. `lean-project` and `warm_cache.py` read the version from
`/opt/lean/template/<tag>`.

One test per row of the PR's table: the Oct 9 image, a later image with its own list, the new
image (v4.36.0) with its own list and without it, and a VM with both shared copies.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import tomllib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

import agent_instructions as ai
import pytest
import tools_list as tm

from zab.core import software

REPO = pathlib.Path(__file__).resolve().parents[2]
ADMIN = REPO / "workshop" / "admin"
FILES = REPO / "workshop" / "ami" / "files"
BUILD_SH = REPO / "workshop" / "ami" / "build.sh"
OCT9 = ADMIN / "tools-nt-agents-2026-v3.json"
TEMPLATE = FILES / "agent-instructions.md"
TOOLS_TOML = FILES / "tools.toml"
#: A Lean release as the texts write it, `v4.34.1`, `4.34.1`, `v4.36.0-rc1`, and not GAP's
#: `4.12.1` or polymake's `4.15`
LEAN_VERSION = re.compile(r"\bv?4\.[2-9]\d\.\d+(?:-rc\d+)?\b")
#: The entries that name a Lean version, in the Oct 9 list and in the images' own
LEAN_ENTRIES = ("Lean 4 and Mathlib", "comparator")


def load_lean_project():
    loader = SourceFileLoader("lean_project_1539", str(FILES / "bin" / "lean-project"))
    module = module_from_spec(spec_from_loader("lean_project_1539", loader))
    loader.exec_module(module)
    return module


lp = load_lean_project()


def pin(name: str) -> str:
    m = re.search(rf"^{name}=(\S+)$", BUILD_SH.read_text(), re.M)
    assert m, name
    return m.group(1)


def image_list(tmp_path: pathlib.Path, tag: str) -> pathlib.Path:
    """The list an image built on Lean `tag` writes (`tools_manifest.py build`): tools.toml's
    entries, the Lean ones' summaries naming `tag`, and Lean's version as its version command
    prints it (`4.36.0`)."""
    tools = []
    for tool in tomllib.loads(TOOLS_TOML.read_text())["tool"]:
        entry = {f: tool[f] for f in ("name", "area", "call", "summary")} | {"version": ""}
        if tool["name"] in LEAN_ENTRIES:
            entry["summary"] = LEAN_VERSION.sub(tag, tool["summary"])
        if tool["name"] == "Lean 4 and Mathlib":
            entry["version"] = tag.removeprefix("v")
        tools.append(entry)
    path = tmp_path / "tools.json"
    data = {"schema": 1, "image": f"zab-workshop-{tag}", "built": "2026-12-14", "tools": tools}
    path.write_text(json.dumps(data))
    return path


def lean_lines(text: str) -> dict[str, str]:
    """The tools section's lines of the Lean entries, by name."""
    return {
        name: line
        for line in text.splitlines()
        for name in LEAN_ENTRIES
        if line.startswith(f"- **{name}**")
    }


def versions(text: str) -> set[str]:
    """Every Lean version the text names, `v` or not, as `v4.x.y`."""
    return {"v" + v.removeprefix("v") for v in LEAN_VERSION.findall(text)}


def told(tmp_path: pathlib.Path, listing: pathlib.Path) -> tuple[str, str]:
    """What the agents and the participant read: the managed block as the rollout splices it
    on the VM, and the `!tools` reply."""
    managed, _ = ai.with_tools(TEMPLATE.read_text(), str(listing))
    manifest = software.load(str(listing))
    reply = software.MISSING if manifest is None else software.render(manifest, 9800)
    return managed, reply


def test_what_a_rollout_sends_every_vm_names_no_lean_version():
    """The rollout's own text, the same for every VM, names no version and says where the VM's
    is; so does the quickstart, which organizers post to every workshop."""
    text = TEMPLATE.read_text()
    assert not LEAN_VERSION.search(text)
    flat = " ".join(text.split())
    for needle in (
        "Their version is this VM's own, and VMs differ: the Lean entry of the tools section "
        "above names it",
        "`lean --version` run in ~/lean/workspace prints it",
        "`lean-project` names the version of each project it creates or links",
        "on one Lean version only: the one its entry in the tools section above names or, "
        "without such an entry, the one `head -n 3 /usr/local/bin/comparator-run` names",
        "A Lean or Mathlib version that this VM doesn't share needs a private copy",
    ):
        assert needle in flat, needle
    assert text.index("<!-- zab:tools -->") < text.index("## Lean 4")  # "above"
    quick = (REPO / "docs" / "quickstart.md").read_text()
    lean = next(line for line in quick.splitlines() if line.startswith("- **Lean 4:**"))
    assert not LEAN_VERSION.search(lean) and "`!tools` shows their version" in lean
    assert "where it lists no Lean, ask an agent" in lean  # Codex round 2: a VM without a list


def test_only_the_oct9_lists_lean_entries_name_a_version_and_it_is_v4_34_1():
    """The one list that comes from the release: its Lean entries say v4.34.1, which every
    image built before the lists has, and nothing else in it names a Lean version."""
    tools = {t["name"]: t for t in json.loads(OCT9.read_text())["tools"]}
    for tool in tools.values():
        if LEAN_VERSION.search(" ".join(tool[f] for f in tm.FIELDS)):
            assert tool["name"] in LEAN_ENTRIES, tool["name"]
    for name in LEAN_ENTRIES:
        assert versions(" ".join(tools[name][f] for f in tm.FIELDS)) == {"v4.34.1"}, name


@pytest.mark.parametrize("image", ["oct9", "later"], ids=["oct9 image", "later image, no list"])
def test_a_vm_without_its_own_list_gets_the_oct9_list_only_from_the_oct9_image(
    tmp_path, monkeypatch, image
):
    """Rows 1 (the Oct 9 image, which has no `tools.toml`) and 2' (a later image, here with
    Lean v4.34.1 installed beside its own, that lost its list): the rollout's list, as
    installed. On the Oct 9 image both Lean entries say v4.34.1. A later image never gets it
    (Codex round 2: an installed v4.34.1 toolchain didn't show comparator was built for it), so
    nothing names a version, and the agents still have `lean --version` and comparator-run's
    header (Codex round 1)."""
    monkeypatch.setattr(tm.os.path, "exists", lambda path: True)  # every `requires` path
    source = tmp_path / "share" / "tools.toml"
    if image == "later":
        source.parent.mkdir()
        source.write_text("schema = 1\n")
    monkeypatch.setattr(tm, "IMAGE_SOURCE", str(source))
    dest = tmp_path / "tools.json"
    outcome = tm.install(str(OCT9), str(dest))
    managed, reply = told(tmp_path, dest)
    if image == "oct9":
        assert outcome.startswith("tools: installed")
        lines = lean_lines(managed)
        assert set(lines) == set(LEAN_ENTRIES)
        assert lines["Lean 4 and Mathlib"].startswith("- **Lean 4 and Mathlib** v4.34.1: ")
        assert "from a Lean v4.34.1 project's root" in lines["comparator"]
        assert versions(managed) == versions(reply) == {"v4.34.1"}
    else:
        assert outcome == f"tools: left alone: this image writes its own list ({source})"
        assert dest.name not in os.listdir(tmp_path) and reply == software.MISSING
        assert f"`{dest}`, can't be used (missing)" in managed
        assert versions(managed) == versions(reply) == set()
        flat = " ".join(managed.split())
        assert "`lean --version` run in ~/lean/workspace prints it" in flat
        assert "the one `head -n 3 /usr/local/bin/comparator-run` names" in flat


def test_a_list_an_earlier_release_left_on_a_later_image_stays_as_it_is(tmp_path, monkeypatch):
    """Codex round 3 on #1540: on a later image that lost its own list, a release before this
    one installed the Oct 9 list; this one writes nothing there, and deletes nothing, so that
    list stays as it was, its Lean entry v4.34.1."""
    monkeypatch.setattr(tm.os.path, "exists", lambda path: True)  # every `requires` path
    dest, source = tmp_path / "tools.json", tmp_path / "share" / "tools.toml"
    monkeypatch.setattr(tm, "IMAGE_SOURCE", str(source))
    assert tm.install(str(OCT9), str(dest)).startswith("tools: installed")  # before the rule
    before = dest.read_bytes()
    source.parent.mkdir()
    source.write_text("schema = 1\n")
    assert tm.install(str(OCT9), str(dest)) == (
        f"tools: left alone: this image writes its own list ({source})"
    )
    assert dest.read_bytes() == before and json.loads(before)["origin"] == tm.ORIGIN
    assert versions(lean_lines(told(tmp_path, dest)[0])["Lean 4 and Mathlib"]) == {"v4.34.1"}


@pytest.mark.parametrize("tag", ["v4.34.1", "v4.36.0"])
def test_a_vm_with_its_images_own_list_reads_that_images_version(tmp_path, tag):
    """Rows 1 (an image since the lists, on v4.34.1) and 2 (the new image, on v4.36.0): the
    rollout keeps the image's list as it is, and the instructions and `!tools` name the
    image's version and no other."""
    own = image_list(tmp_path, tag)
    before = own.read_text()
    assert tm.install(str(OCT9), str(own)) == f"tools: kept the image's own {own}"
    assert own.read_text() == before
    managed, reply = told(tmp_path, own)
    lines = lean_lines(managed)
    assert lines["Lean 4 and Mathlib"].startswith(f"- **Lean 4 and Mathlib** {tag[1:]}: ")
    assert f"Mathlib {tag}" in lines["Lean 4 and Mathlib"]
    assert f"Lean {tag} project" in lines["comparator"]
    assert versions(managed) == versions(reply) == {tag}


def test_the_images_own_text_names_the_version_build_sh_pins():
    """The image's list is written from tools.toml at the build's commit, and the smoke project
    and comparator-run come with the image: each names the toolchain build.sh pins, so that a
    change of the pins can't leave them behind."""
    toolchain, tag = pin("LEAN_TOOLCHAIN"), pin("MATHLIB_TAG")
    assert toolchain == f"leanprover/lean4:{tag}"
    tools = {t["name"]: t for t in tomllib.loads(TOOLS_TOML.read_text())["tool"]}
    for name in LEAN_ENTRIES:
        assert versions(tools[name]["summary"]) == {tag}, name
    assert f"Mathlib {tag}" in tools["Lean 4 and Mathlib"]["summary"]
    assert (FILES / "smoke" / "comparator" / "lean-toolchain").read_text() == toolchain + "\n"
    # the instructions' fallback where the list has no comparator entry: `head -n 3` of it
    head = (FILES / "bin" / "comparator-run").read_text().splitlines()[:3]
    assert versions("\n".join(head)) == {tag}


@pytest.fixture
def root(tmp_path):
    """lean-project's `/opt/lean`; afterwards writable again, so that pytest can delete it."""
    yield tmp_path / "opt" / "lean"
    for dirpath, _, _ in os.walk(tmp_path):
        os.chmod(dirpath, 0o700)


def shared_copy(root: pathlib.Path, tmp_path: pathlib.Path, tag: str) -> pathlib.Path:
    """A workspace on Lean `tag`, installed as the shared copy under `root`."""
    ws = tmp_path / f"ws-{tag}"
    (ws / ".lake" / "packages" / "mathlib").mkdir(parents=True)
    (ws / "lean-toolchain").write_text(f"leanprover/lean4:{tag}\n")
    (ws / "lakefile.toml").write_text(
        'name = "workspace"\n\n[[require]]\nname = "mathlib"\nscope = "leanprover-community"\n'
        f'rev = "{tag}"\n\n[[lean_lib]]\nname = "Workspace"\n'
    )
    rev = {"v4.34.1": "d13f23b7", "v4.36.0": "fc4f59e5"}[tag]
    packages = [{"name": "mathlib", "rev": rev, "inputRev": tag, "type": "git"}]
    (ws / "lake-manifest.json").write_text(json.dumps({"name": "workspace", "packages": packages}))
    lp.install(ws, root)
    return ws


def test_a_vm_with_both_shared_copies_names_each_one_where_it_is_used(tmp_path, root):
    """Row 3, which nothing builds yet (`lean-project --install` twice): a new project takes the
    newest copy and says so, `--repair` links each project to the copy of its own version, and
    a project on neither names both."""
    old, new = (shared_copy(root, tmp_path, tag) for tag in ("v4.34.1", "v4.36.0"))
    assert [s.tag for s in lp.installed(root)] == ["v4.34.1", "v4.36.0"]
    made = lp.new(tmp_path / "topic" / "lean", None, root)
    assert "using the shared Mathlib (v4.36.0)" in made
    for ws, tag in ((old, "v4.34.1"), (new, "v4.36.0")):
        project = tmp_path / f"repo-{tag}"
        project.mkdir()
        for name in ("lean-toolchain", "lakefile.toml", "lake-manifest.json"):
            (project / name).write_text((ws / name).read_text())
        assert lp.repair(project, root) == f"linked to the shared Mathlib ({tag})"
    other = tmp_path / "repo-other"
    other.mkdir()
    for name in ("lakefile.toml", "lake-manifest.json"):
        (other / name).write_text((new / name).read_text())
    (other / "lean-toolchain").write_text("leanprover/lean4:v4.37.0\n")
    note = lp.repair(other, root)
    assert note.startswith("not linked: it uses Lean v4.37.0, Mathlib v4.36.0 = fc4f59e5; ")
    assert (
        "the shared copies are Lean v4.34.1, Mathlib v4.34.1 = d13f23b7 and Lean v4.36.0, "
        "Mathlib v4.36.0 = fc4f59e5." in note
    )
