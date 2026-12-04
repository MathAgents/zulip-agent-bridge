"""`workshop/adminserver/files-host-paths` (#993): the files host's code, whose `files_tree`
deploy.sh records and `!upgrade-server`'s plan compares. It must hold what the files host's
update stages, but the version string, and every zab module its server imports, so that a
release that changes what the files host runs always changes its files_tree."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LIST = ROOT / "workshop" / "adminserver" / "files-host-paths"
README = (ROOT / "workshop" / "files" / "README.md").read_text()
#: deploy.sh's PATH_RE
PLAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*(/[A-Za-z0-9_][A-Za-z0-9._+-]*)*")
#: staged by the update, left out of the list: it holds the version string alone
VERSION_FILE = "src/zab/__init__.py"


def listed() -> list[str]:
    lines = LIST.read_text().splitlines()
    return [line for line in lines if line and not line.startswith("#")]


def covered(path: str, paths: list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in paths)


def test_each_path_is_plain_and_in_the_tree():
    paths = listed()
    assert paths and len(set(paths)) == len(paths)
    for path in paths:
        assert PLAIN.fullmatch(path) and (ROOT / path).exists(), path
    assert VERSION_FILE not in paths
    assert (ROOT / VERSION_FILE).read_text().count("\n") <= 4  # still the version alone
    # the tag checks' package, which the update helper imports as root (#993): a docstring alone
    (doc,) = ast.parse((ROOT / "src/zab/admin/__init__.py").read_text()).body
    assert isinstance(doc, ast.Expr) and isinstance(doc.value, ast.Constant)


def test_the_update_stages_the_list_and_the_version_file():
    """The runbook's step 3 (`Updating a running server`) and §2's install archive exactly the
    listed paths and the version file."""
    commands = re.findall(r"archive HEAD ((?:[^|\n]|\\\n)+?) *\|", README)
    assert len(commands) == 2, commands
    for command in commands:
        staged = command.replace("\\\n", " ").split()
        assert sorted(staged) == sorted([*listed(), VERSION_FILE])


def _zab_imports(path: Path) -> set[str]:
    """The zab modules `path` imports, by their dotted names, relative imports resolved."""
    src = ROOT / "src"
    package = path.relative_to(src).parent.parts if path.is_relative_to(src) else ()
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package[: len(package) - node.level + 1]
                base = ".".join([*parts, *([node.module] if node.module else [])])
            found.add(base)
            found |= {f"{base}.{alias.name}" for alias in node.names}
    return {name for name in found if name == "zab" or name.startswith("zab.")}


def _module_files(name: str) -> list[str]:
    """The source files importing `name` loads: each package's __init__.py down to it, and the
    module itself (none for a name that is an attribute, not a module)."""
    parts = name.split(".")
    files = []
    for n in range(1, len(parts) + 1):
        stem = "src/" + "/".join(parts[:n])
        if (ROOT / stem / "__init__.py").exists():
            files.append(f"{stem}/__init__.py")
        elif (ROOT / f"{stem}.py").exists():
            files.append(f"{stem}.py")
    return files


def test_every_zab_module_the_files_host_imports_is_listed():
    """From each Python file of the listed paths, through every zab module it imports, the
    closure is listed, but the version file."""
    paths = listed()
    todo = [p for p in sorted(ROOT.glob("workshop/files/**/*.py")) if "__pycache__" not in p.parts]
    for path in paths:
        todo += [ROOT / path] if path.endswith(".py") else sorted((ROOT / path).rglob("*.py"))
    seen: set[Path] = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        for name in _zab_imports(path):
            for file in _module_files(name):
                if file != VERSION_FILE:
                    assert covered(file, paths), f"{path.relative_to(ROOT)} imports {file}"
                    todo.append(ROOT / file)
    assert ROOT / "src/zab/workspace/denylist.py" in seen  # server.py's import, followed
    assert ROOT / "src/zab/admin/tagcheck.py" in seen  # the update helper's (#993)
