"""CI's cut of the offline suite in parts (`.github/workflows/tests.yml`; AGENTS.md §4.4): on a
pull request and on a push, every test is selected by exactly one job of each Python version,
but the `slow` ones, a push's alone, and the deploy rig, a pull request's on 3.12 alone (#1426).

The workflow is read as written: its triggers, each job's `if:`, matrix and environment, its
steps' keys, and the script that runs pytest, which runs here with a stand-in `uv` for its exit
status and pytest's whole argument list. A key, an expression or an argument that isn't known
here fails the check, since it may leave tests out.

It is there for a plain edit of the workflow, one a maintainer might make, that drops, doubles
or narrows a selection. It is not proof against a workflow written to tell this check from a
runner, as by a command that asks what it runs on. Nor does it read pytest's own configuration
(pyproject.toml, tests/conftest.py), the other workflow files, the runner's image, the time
limits (a step cut short fails), what an earlier step's script does to the checkout, or skips
inside the tests, as where a tool is not installed."""

import ast
import functools
import itertools
import json
import os
import re
import subprocess
import textwrap
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any

import pytest

ROOT = Path(__file__).parents[2]
WORKFLOW = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
MODULES = sorted(
    str(p.relative_to(ROOT))
    for pattern in ("test_*.py", "*_test.py")  # pytest's own `python_files`
    for p in (ROOT / "tests").rglob(pattern)
)
VERSIONS = ("3.12", "3.13", "3.14")
MARKS = ("deploy_rig", "slow", "timing")
#: What the workflow, a job that runs pytest and its steps may say. Left out on purpose:
#: `continue-on-error`, `needs`, `defaults`, `shell`, `working-directory`, a job's `concurrency`, a
#: matrix's `include` and `exclude`, and an `if:` on a step that prepares the tests.
WORKFLOW_KEYS = {"name", "on", "permissions", "concurrency", "jobs"}
#: The workflow's own `concurrency`, as it must read: a push to a pull request ends the replaced
#: commit's run, and nothing ends a push to main's, the only run of its `slow` tests.
CONCURRENCY = {
    "group": "tests-${{ github.event.pull_request.number || github.run_id }}",
    "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
}
JOB_KEYS = {"name", "if", "runs-on", "timeout-minutes", "strategy", "env", "steps"}
STEP_KEYS = {"name", "timeout-minutes", "run"}
ENV = {"UV_PYTHON", "ZAB_REQUIRE_NFT", "PART", "NOT_SLOW"}
#: Said with every failure to read the workflow, which may be of an edit that is right.
TEACH = (
    "tests/tools/test_ci_parts.py can't read this edit of tests.yml. If the edit leaves out no "
    "test and runs none twice, write it in a form the workflow has already, or add the form "
    "here: a key or a variable to WORKFLOW_KEYS, JOB_KEYS, STEP_KEYS or ENV, an argument of "
    "pytest to selection(), an action's input or a trigger to selected()."
)


def scalar(text: str) -> Any:
    text = re.sub(r"(^|\s+)#.*", "", text)
    assert not re.match(r"[&*{>|!%@`\"]|\d+\.", text), f"not read: {text!r}"
    if text.startswith("["):
        return [scalar(item.strip()) for item in text.strip("[]").split(",")]
    if re.fullmatch(r"'[^']*'|\d+", text):
        return ast.literal_eval(text)
    return {"true": True, "false": False, "": None}.get(text, text)


def read(lines: list[str]) -> Any:
    """The YAML of `lines`, in the few forms the workflow uses (the project depends on no YAML
    parser); another form fails."""
    lines = list(itertools.dropwhile(lambda n: re.match(r" *(#|$)", n), lines))
    indent = len(lines[0]) - len(lines[0].lstrip())
    items, keys = [], {}
    while lines:
        line, nested = lines.pop(0), []
        while lines and (not lines[0].strip() or lines[0].startswith(" " * (indent + 1))):
            nested.append(lines.pop(0))
        if re.match(r" *(#|$)", line):
            continue
        if line.startswith(" " * indent + "- "):
            items.append(read([line.replace("- ", "  ", 1), *nested]))
            continue
        pair = re.fullmatch(rf" {{{indent}}}([\w-]+):(?: +(.*))?", line)
        assert pair and pair[1] not in keys, f"not read: {line!r}"
        key, value = pair[1], pair[2] or ""
        if value == "|":
            keys[key] = textwrap.dedent("\n".join(nested)) + "\n"
        elif all(re.match(r" *(#|$)", n) for n in nested):
            keys[key] = scalar(value)
        else:
            assert scalar(value) is None, f"not read: {line!r}"
            keys[key] = read(nested)
    assert not (items and keys), f"a list and a mapping in one: {keys}"
    return items or keys


def value(text: Any, event: str, matrix: dict[str, str]) -> Any:
    """What GitHub makes of a value: an expression `${{ … }}`, whole, or the text itself. Its
    `&&` and `||` give an operand, as Python's `and` and `or` do. Its `==` ignores case, so the
    event's name in lower case is all that one may compare."""
    expression = re.fullmatch(r"\$\{\{ (.*) \}\}", str(text))
    if not expression:
        assert "${{" not in str(text), f"not read: {text!r}"
        return text
    other = re.sub(r"github\.event_name [!=]= '(pull_request|push)'", "", expression[1])
    assert not re.search(r"[=<>]", other), f"not read: {text!r}"
    names = {
        "github": SimpleNamespace(event_name=event),
        "matrix": SimpleNamespace(**matrix),
        "fromJSON": json.loads,
        "__builtins__": {},
    }
    return eval(expression[1].replace("&&", " and ").replace("||", " or "), names)  # noqa: S307


@functools.cache
def runs(
    script: str, env: tuple[tuple[str, str], ...], bin_dir: Path
) -> list[tuple[str, list[str]]]:
    """The Python version and the arguments of the pytest that a step's script runs, if any, as
    GitHub's shell runs it (`bash -e`), taken with a stand-in `uv`; the step must fail when
    pytest does, with any of its statuses, and run no second pytest then, which may pass without
    the test that failed. The stand-in writes its calls to a file of its own, and a variable not
    given here is looked for in the script's text: no redirection hides either."""
    assert "${{" not in script, f"GitHub fills it in first: give it by the step's env: {script}"
    # any other would run here, the whole suite and this test in it
    other = re.search(r"(?<!\buv run )pytest|[/.]uv\b|-m uv\b", script)
    assert not other, f"`pytest` other than as `uv run pytest`: {script}"
    own = set(re.findall(r"(?<![\w$-])(\w+)\+?=|\bfor (\w+)", script))
    known = {"CI", "PIPESTATUS", *dict(env), *itertools.chain(*own)}
    unknown = set(re.findall(r"\$\{?[#!]?(\w+)", script)) - known
    assert not unknown, f"variables not given here: {unknown}: {script}"
    uv, record = bin_dir / "uv", bin_dir / "calls"
    if not uv.exists():
        uv.write_text(
            f"#!/bin/sh\nexec >> '{record}'\n"
            """printf '%s\\037' "$UV_PYTHON" "$PWD" "$PYTEST_ADDOPTS" "$@"\n"""
            "echo\nexit $EXIT\n"
        )
        uv.chmod(0o755)

    def bash(status: int) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        record.write_text("")
        path = f"{bin_dir}:{os.environ['PATH']}"
        done = subprocess.run(  # noqa: S603
            ["bash", "--norc", "-e", "-c", script],  # noqa: S607
            cwd=ROOT,
            env={**dict(env), "PATH": path, "EXIT": str(status), "CI": "true"},
            capture_output=True,
            text=True,
        )
        return done, [line.split("\037")[:-1] for line in record.read_text().splitlines()]

    done, calls = bash(0)
    assert done.returncode == 0, f"the step fails when pytest passes: {done}"
    assert len(calls) <= 1, f"the first may fail unseen: {script}"
    for call in calls:
        assert call[1:5] == [str(ROOT), "", "run", "pytest"], f"not read: {call}"
    for status in range(1, 6):  # failed, interrupted, internal error, usage, no test
        failed, then = bash(status)
        assert failed.returncode, f"the step passes when pytest fails ({status}): {script}"
        assert then == calls, f"a second pytest when the first fails ({status}): {script}"
    return [(call[0], call[5:]) for call in calls]


def selection(args: list[str]) -> tuple[str, tuple[str, ...]]:
    """The marker expression and the test modules of these arguments of pytest."""
    marks, given, ignored, rest = [], [], [], iter(args)
    for arg in rest:
        if arg == "-m":
            marks.append(next(rest))
        elif arg.startswith("--ignore="):
            ignored.append(arg.removeprefix("--ignore="))
        elif not arg.startswith("-"):
            given.append(arg)
        elif arg in ("-n", "-p"):
            assert (arg, next(rest)) in (("-n", "auto"), ("-p", "no:xdist")), args
        else:
            assert re.fullmatch(r"-rs|--durations=\d+", arg), f"{arg}: may leave tests out"
    assert len(marks) == 1, f"not one -m: {args}"  # pytest takes the last
    unknown = set(re.findall(r"\w+", marks[0])) - {*MARKS, "and", "or", "not"}
    assert not unknown, f"marks not read: {unknown}"  # `True` is a mark to pytest, too
    for path in given + ignored:
        assert (ROOT / path).exists(), f"{path}, named in tests.yml, is not in the tree"
    given, ignored = ([os.path.relpath(ROOT / p, ROOT) for p in ps] for ps in (given, ignored))

    def under(module: str, paths: list[str]) -> bool:
        return any(module == p or module.startswith(f"{p}/") for p in paths)

    # as pytest 9.1 has it: a path inside another one given is dropped, and an `--ignore` counts
    # only below a path given, not for that path itself, whether a file or a directory
    given = given or ["tests"]
    tops = {p for p in given if not under(p, [q for q in given if q != p])}
    below = {p: [i for i in ignored if i != p and under(i, [p])] for p in tops}
    where = [m for m in MODULES if any(under(m, [p]) and not under(m, below[p]) for p in tops)]
    assert where, f"no test module: {args}"
    return marks[0], tuple(where)


def selected(text: str, event: str, bin_dir: Path) -> Counter:
    """How many jobs of the workflow `text` select, on `event`, the tests of each module that
    have each set of marks, on each version."""
    workflow = read(text.splitlines())
    assert workflow.keys() <= WORKFLOW_KEYS, workflow.keys()
    assert workflow["on"] == {"push": {"branches": ["main"]}, "pull_request": None}
    assert workflow["concurrency"] == CONCURRENCY, workflow["concurrency"]
    count = Counter()
    for name, job in workflow["jobs"].items():
        steps = job.get("steps", [])
        if not any("pytest" in step.get("run", "") for step in steps):
            continue
        assert job.keys() <= JOB_KEYS, f"{name}: {job.keys() - JOB_KEYS}"
        if not value(f"${{{{ {job.get('if', 'True')} }}}}", event, {}):
            continue
        strategy = job.get("strategy", {"matrix": {}})
        assert strategy.keys() == {"matrix"}, f"{name}: {strategy}"
        axes = {key: value(axis, event, {}) for key, axis in strategy["matrix"].items()}
        assert axes.keys() <= {"python", "part"}, f"{name}: {axes}"
        for chosen in itertools.product(*axes.values()):
            matrix = dict(zip(axes, chosen, strict=True))
            for step in steps:
                env = {**job.get("env", {}), **step.get("env", {})}
                assert env.keys() <= ENV, f"{name}: {env.keys() - ENV}"
                assert "GITHUB_" not in step.get("run", ""), f"{name}: {step}"
                if "uses" in step:  # the commit under test, whole
                    assert step.keys() == {"uses", "timeout-minutes", "with"}, step
                    assert step["with"].keys() <= {"persist-credentials", "python-version"}, step
                    continue
                if "pytest" not in step["run"]:
                    assert step.keys() <= STEP_KEYS, f"{name}: {step}"
                    continue
                assert step.keys() <= STEP_KEYS | {"if", "env"}, f"{name}: {step}"
                if not value(f"${{{{ {step.get('if', 'True')} }}}}", event, matrix):
                    continue
                env = {key: str(value(v, event, matrix)) for key, v in env.items()}
                for version, args in runs(step["run"], tuple(env.items()), bin_dir):
                    marks, where = selection(args)
                    for has in itertools.product((False, True), repeat=len(MARKS)):
                        names = {**dict(zip(MARKS, has, strict=True)), "__builtins__": {}}
                        if eval(marks, names):  # noqa: S307
                            if names["timing"]:  # an xdist worker skips them (tests/conftest.py)
                                assert "no:xdist" in args and "-n" not in args, args
                            count.update((version, m, has) for m in where)
    return count


def due(event: str) -> Counter:
    """The same, as §4.4 has it: once each, wherever they run."""
    sets = itertools.product((False, True), repeat=len(MARKS))
    kinds = [dict(zip(MARKS, has, strict=True)) for has in sets]
    return Counter(
        (version, module, tuple(has.values()))
        for version in VERSIONS
        for has in kinds
        for module in MODULES
        if event == "push"
        or (not has["slow"] and (version == "3.12" or has["timing"] or not has["deploy_rig"]))
    )


def check(text: str, bin_dir: Path) -> None:
    for event in ("pull_request", "push"):
        try:
            got, want = selected(text, event, bin_dir), due(event)
        except Exception as exc:
            exc.add_note(TEACH)
            raise
        wrong = [
            f"{version}, {module}, {[m for m, h in zip(MARKS, has, strict=True) if h]}: "
            f"in {got[version, module, has]} jobs, not {want[version, module, has]}"
            for version, module, has in sorted(got.keys() | want.keys())
            if got[version, module, has] != want[version, module, has]
        ]
        assert not wrong, f"{event}: {len(wrong)} wrong, the first {wrong[:5]}"


@pytest.fixture(scope="module")
def bin_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("bin")


def test_every_test_is_in_one_job_of_each_version(bin_dir):
    check(WORKFLOW, bin_dir)


#: The line that runs pytest in the `test` and `rigs` jobs' steps, and changes to the workflow
#: that leave tests out or run them twice, each with what the check says of it.
RUN = 'uv run pytest -n auto -m "$marks" -rs --durations=20 "${where[@]}"'
RIG_RUN = RUN.replace("$marks", "deploy_rig and not slow and not timing")
PARTS = """'["workshop", "others"]' || '["workshop", "others", "rigs"]'"""
RIG_IF = "    if: github.event_name == 'pull_request'\n"
SCRIPT_STEP = "      - name: Run this part's tests\n"
MUTANTS = {
    # what pytest is given (#1426, N1)
    "-k": (RUN, f"{RUN} -k 'not slow_start'", "-k: may leave"),
    "--deselect": (RUN, f"{RUN} --deselect=tests/core/test_fork.py::test_x", "--deselect=.* may"),
    "--ignore-glob": (RIG_RUN, f"{RIG_RUN} --ignore-glob='*_units.py'", "--ignore-glob=.* may"),
    "--ignore": (RUN, f"{RUN} --ignore=tests/core", "tests/core/.* in 0 jobs, not 1"),
    "--ignore of a directory/": (RUN, f"{RUN} --ignore=./tests/core/", "in 0 jobs, not 1"),
    "a path": (RIG_RUN, f"{RIG_RUN} tests/core/test_fork.py", "test_fork.py.* in 2 jobs, not 1"),
    "a path alone": ("-m timing", "-m timing tests/admin", "timing.*in 0 jobs, not 1"),
    "a second -m": (RUN, f"{RUN} -m 'not contract'", "not one -m"),
    "a marker": ('marks="not deploy_rig and', 'marks="not deploy_rig and not live and', "'live'"),
    "a marker named True": ("-m timing", "-m 'timing and True'", "marks not read: {'True'}"),
    "workers for timing, said otherwise": (
        '-p no:xdist -m "timing and not slow"', '-n auto -m "not (not timing or slow)"',
        "'-n', 'auto'"),
    "a marker dropped": ('marks="not deploy_rig and', 'marks="', "in 2 jobs, not 1"),
    "a rig marker": ('"deploy_rig and not slow and', '"deploy_rig and slow and',
        "in 0 jobs, not 1"),
    "workers for timing": ("-p no:xdist -m timing", "-n auto -m timing", "'-n', 'auto'"),
    "options by the environment": (
        "          NOT_SLOW:", "          PYTEST_ADDOPTS: -x\n          NOT_SLOW:", "ADDOPTS"),
    "options by the script": (RUN, f"PYTEST_ADDOPTS=-x {RUN}", "not read: .*'-x'"),
    "a variable of the runner's": (RUN, f'[ -n "$RUNNER_OS" ] || {RUN}',
        "variables not given here: {'RUNNER_OS'}"),
    "a variable of the runner's, by default": (RUN, f'[ -z "${{RUNNER_OS:-}}" ] || {RUN}',
        "variables not given here: {'RUNNER_OS'}"),
    "a variable the check has": (
        RUN, f'[ -z "${{CI:-}}" ] || where+=(--ignore=tests/core); {RUN}', "in 0 jobs, not 1"),
    "an expression in the script": (
        RUN, f"[ '${{{{ matrix.python }}}}' != '3.14' ] || where+=(--ignore=tests/core); {RUN}",
        "by the step's env"),
    "another directory": (RUN, f"cd tests && {RUN}", "not read: .*/tests'"),
    # the parts (#1426)
    "a directory in two": ("--ignore=tests/workshop ", "", "tests/workshop/.* in 2 jobs, not 1"),
    "a path that is gone": ("tests/admin) ;;", "tests/admins) ;;", "admins, named in tests.yml"),
    "a part gone": ("part: ['deploy', 'others']", "part: ['others']", "in 0 jobs, not 1"),
    "a part gone from a push": (PARTS, PARTS.replace(', "rigs"', ""), "push: .* in 0 jobs, not 1"),
    "a part no script knows": (PARTS, PARTS.replace('"]', '", "x"]', 1), "no such part: x"),
    # what surrounds the scripts (#1426, N2)
    "slow left out of a push": ("' and not slow' || ''", "'' || ' and not slow'",
        "in 0 jobs, not 1"),
    "a job's if": (RIG_IF, RIG_IF.replace("==", "!="), "pull_request: .* in 0 jobs, not 1"),
    "a job's if in capitals": (RIG_IF, "    if: github.event_name != 'PUSH'\n", "not read"),
    "a job's if in quotes": (RIG_IF, '    if: "false"\n', "not read"),
    "a job's if gone": (RIG_IF, "", "push: .* in 2 jobs, not 1"),
    "a step's if": (SCRIPT_STEP, f"{SCRIPT_STEP}        if: github.event_name == 'push'\n",
        "in 0 jobs, not 1"),
    "a step's if turned": ("if: github.event_name != ", "if: github.event_name == ",
        "timing.*in 2 jobs, not 1"),
    "never": (SCRIPT_STEP, f"{SCRIPT_STEP}        if: false\n", "in 0 jobs, not 1"),
    "a preparing step's if": (
        "      - name: Install age", "      - if: false\n        name: Install age", "'if': False"),
    "a step that may fail": (
        SCRIPT_STEP, f"{SCRIPT_STEP}        continue-on-error: true\n",
        "'continue-on-error': True"),
    "a job that may fail": (RIG_IF, f"{RIG_IF}    continue-on-error: true\n", "continue-on-error"),
    "a job after another": (RIG_IF, f"{RIG_IF}    needs: changelog\n", "needs"),
    "|| true": (RUN, f"{RUN} || true", "the step passes when pytest fails"),
    "|| a message": (RUN, f'{RUN} || echo "tests failed: $?"',
        "the step passes when pytest fails"),
    "a variable of the runner's, on failure": (
        RUN, f'{RUN} || {{ [ -n "$RUNNER_OS" ]; }} 2>/dev/null',
        "variables not given here: {'RUNNER_OS'}"),
    "failed tests let by": (RUN, f"{RUN} || [ $? = 1 ]", "the step passes when pytest fails"),
    "two pytests": (RUN, f"{RUN} || true\n          {RUN}", "the first may fail unseen"),
    "a second pytest for what failed": (RUN, f"{RUN} || uv run pytest --lf",
        "a second pytest when the first fails"),
    "pytest without uv": (RUN, RUN.replace("uv run", "python -m"), "other than as `uv run pytest`"),
    "a pipe": (RUN, f"{RUN} | cat", "the step passes when pytest fails"),
    "a second pytest, its output elsewhere": (RUN, f"{RUN}; {RUN} >/dev/null",
        "the first may fail unseen"),
    "another uv": (RUN, f"python -m {RUN}", "other than as `uv run pytest`"),
    "no pytest": (RUN, f"echo {RUN}", "the step passes when pytest fails"),
    "a part without pytest": ("workshop) where=(tests/workshop",
        "workshop) exit 0; where=(tests/workshop", "the step passes when pytest fails"),
    "exclude": ("        part: ['deploy', 'others']\n",
        "        part: ['deploy', 'others']\n        exclude: [others]\n", "'exclude'"),
    "a version gone": ("python: ['3.12', '3.13', '3.14']", "python: ['3.12', '3.14']",
        "3.13, .*in 0 jobs"),
    "one interpreter for all": ("UV_PYTHON: ${{ matrix.python }}", "UV_PYTHON: '3.14'",
        "3.12, .*in 0 jobs"),
    "one interpreter by the script": (RUN, f"UV_PYTHON=3.12 {RUN}", "in 3 jobs, not 1"),
    "another commit": ("          persist-credentials: false\n",
        "          persist-credentials: false\n          ref: main\n",
        "'ref': 'main'"),
    "a trigger's filter": ("  pull_request:\n", "  pull_request:\n    paths: ['src/**']\n",
        "'paths'"),
    "main's runs end one another": ("|| github.run_id }}", "|| github.ref }}", "github.ref"),
    "a push's run may be ended": ("${{ github.event_name == 'pull_request' }}\njobs:",
        "true\njobs:", "'cancel-in-progress': True"),
}  # fmt: skip


@pytest.mark.parametrize(("old", "new", "said"), MUTANTS.values(), ids=MUTANTS)
def test_a_workflow_that_drops_or_doubles_tests_fails(bin_dir, old, new, said):
    """The kinds of change that #1426's notes N1 and N2 name, and those to the cut itself."""
    assert old in WORKFLOW
    with pytest.raises(AssertionError, match=said):
        check(WORKFLOW.replace(old, new, 1), bin_dir)


@pytest.mark.parametrize("where", [">&2", ">/dev/null 2>&1", ">'{}/log'"])
def test_a_second_pytest_on_failure_is_seen_wherever_its_output_goes(bin_dir, where):
    with TemporaryDirectory() as tmp:  # tmp_path's name has `pytest` in it, which is refused
        again = f"{RUN} || uv run pytest --lf {where.format(tmp)}"
        with pytest.raises(AssertionError, match="a second pytest when the first fails"):
            check(WORKFLOW.replace(RUN, again, 1), bin_dir)


def test_a_path_given_and_ignored_is_selected_as_pytest_does():
    """What `--collect-only` of pytest 9.1.1 collected for each."""
    this, ignore = "tests/tools/test_ci_parts.py", "--ignore=tests/tools/test_ci_parts.py"
    beside = tuple(m for m in MODULES if m.startswith("tests/tools/") and m != this)
    assert selection(["-m", "slow", this, ignore])[1] == (this,)
    assert selection(["-m", "slow", this, "--ignore=tests/tools"])[1] == (this,)
    assert selection(["-m", "slow", "tests/tools", "--ignore=tests/tools", ignore])[1] == beside
    assert selection(["-m", "slow", "tests/tools", this, ignore])[1] == beside  # one path, then


def test_an_edit_that_changes_no_selection_passes_or_is_told_what_to_do(bin_dir):
    said = f'{RUN} || {{ echo "::error::tests failed"; exit 1; }}'
    check(WORKFLOW.replace(RUN, said, 1), bin_dir)
    with pytest.raises(AssertionError) as unread:
        check(WORKFLOW.replace(RUN, f"{RUN} -v", 1), bin_dir)
    assert unread.value.__notes__ == [TEACH]
