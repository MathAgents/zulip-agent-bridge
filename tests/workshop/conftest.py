"""The `workshop/aws/`, `admin/`, `ami/` and `adminserver/` scripts are standalone (not in the
package): import them by path."""

import pathlib
import shutil
import subprocess
import sys

import pytest

WORKSHOP = pathlib.Path(__file__).resolve().parents[2] / "workshop"
#: bash 5.2's EXIT-trap race in its smallest form: a child signals the shell and exits 1, and a
#: trap's test takes that status for its own (#1374).
RACE = """S=; trap '[ -z "$S" ] || echo misfired' EXIT; sh -c 'kill -HUP "$PPID"; exit 1'"""
for sub in ("aws", "admin", "ami", "adminserver"):
    path = str(WORKSHOP / sub)
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture(autouse=True)
def _no_push_config_deploy_record(monkeypatch, _no_deploy_record):
    """push_config's `DEPLOYS`, the bot's (`tests/conftest.py`): a path of the test's own that
    holds none yet, never the host's (#1364, Codex round 2 on #1416)."""
    import push_config

    from zab.admin import kept

    monkeypatch.setattr(push_config, "DEPLOYS", pathlib.Path(kept.DEPLOYS))


@pytest.fixture(autouse=True)
def _no_tools_list_image_source(monkeypatch):
    """tools_list's `IMAGE_SOURCE`, a path that holds none, never the host's: on a workshop
    image, which has it, `install` would write nothing (Codex round 3 on #1540). A test of an
    image that has it sets its own."""
    import tools_list

    monkeypatch.setattr(tools_list, "IMAGE_SOURCE", "/nonexistent/zab-tests/tools.toml")


@pytest.fixture(autouse=True)
def no_github_token(monkeypatch):
    """No test here reaches the real GitHub: `final_sync.main` (and so the ending scripts'
    tests) checks repositories only with a token from the environment (#714)."""
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


@pytest.fixture(scope="session")
def slowfork(tmp_path_factory) -> dict[str, str]:
    """The environment that forces bash 5.2's EXIT-trap race on every run (`slowfork.c`; #1388,
    from #1378's review): the shim, built once a process, and shown to force it on `RACE`.
    Skipped off Linux (`LD_PRELOAD`, `waitid`), without a C compiler, or with a bash other than
    5.2 where `RACE` doesn't misfire (5.3, say): the tests that read each trap's shape, and run
    its clean-up unforced, are what covers it there. Where it should run, on Linux with a
    compiler, a shim that doesn't build, or a bash 5.2 the shim doesn't force, fails rather
    than skips, so that nothing turns the forced tests off unseen (Codex round 1 on #1440)."""
    if sys.platform != "linux":
        pytest.skip("the shim is Linux's (LD_PRELOAD, waitid)")
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        pytest.skip("no C compiler: bash's EXIT-trap race can't be forced here")
    built = tmp_path_factory.mktemp("slowfork") / "slowfork.so"
    source = pathlib.Path(__file__).with_name("slowfork.c")
    made = subprocess.run([cc, "-O2", "-shared", "-fPIC", "-o", built, source, "-ldl"],  # noqa: S603
                          capture_output=True, text=True, check=False)  # fmt: skip
    if made.returncode:
        pytest.fail(f"the shim didn't build ({cc}): {made.stderr[-600:]}")
    # by its name, found on the library path: LD_PRELOAD splits at spaces, which a --basetemp
    # may hold (Codex round 2 on #1440)
    env = {"LD_PRELOAD": built.name, "LD_LIBRARY_PATH": str(built.parent)}
    # The probe alone waits up to 10 s for its child: an `sh` slower than the shim's own second,
    # on a loaded machine, would fail every forced test of this process (#1441 item 4)
    probe = subprocess.run(["/usr/bin/env", "--default-signal=HUP", "/bin/bash", "-c", RACE],  # noqa: S603
                           env={"PATH": "/usr/bin:/bin", "SLOWFORK_MS": "10000", **env},
                           capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    if probe.stdout != "misfired\n":
        asked = ["/bin/bash", "-c", 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"']
        version = subprocess.run(asked, capture_output=True, text=True, check=False).stdout  # noqa: S603
        if version.strip() == "5.2":
            pytest.fail(f"bash 5.2's EXIT-trap race isn't forced under the shim: {probe!r}")
        pytest.skip(f"bash {version.strip()}'s EXIT trap doesn't take the race's status")
    return env


@pytest.fixture
def checker(monkeypatch):
    """The re-pack's socket, served as systemd serves `zab-archive-check.socket` (`checker.py`),
    and `collect_exports.py` pointed at it."""
    import collect_exports

    from .checker import Checker

    served = Checker()
    monkeypatch.setattr(collect_exports, "CHECKER_SOCKET", served.path)
    yield served
    served.close()
