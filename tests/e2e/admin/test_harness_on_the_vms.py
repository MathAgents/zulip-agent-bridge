"""A34 offline (#1163): its edit run on the config `push_config.py` writes, and the whole part
walked against a bot and a VM stood in for, whose lines are `zab.admin.kept`'s own."""

import asyncio
import subprocess
import sys
import tomllib
from types import SimpleNamespace

import pytest

from e2e.admin import conftest
from e2e.admin import test_scenarios_4_without_interrupting as a30
from e2e.admin import test_scenarios_5_on_the_vms as a34
from e2e.admin.harness import settle
from e2e.admin.test_harness_chain import cancelled
from e2e.harness.cleanup import Leftover
from e2e.harness.config import CHECKOUT
from zab.admin import kept

sys.path.insert(0, str(CHECKOUT / "workshop" / "admin"))
import push_config as pc  # the workshop scripts' own directory, as their tests have it

ROW = {"slug": "zab-test-b", "email": "b@example.com", "github": "b"}
RC = "v0.2.27rc46"


def test_the_edit_throws_the_switch_alone(tmp_path):
    """The file as push_config.py writes it, its mode kept and nothing of it printed; a second
    run, or a config without that one line, is refused and changes nothing."""
    path = tmp_path / ".config" / "zab" / "config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(pc.render_config_toml(ROW, multi_party=True, claude_steer=True))
    path.chmod(0o640)
    was = tomllib.loads(path.read_text())

    def edit():
        return subprocess.run(  # noqa: S603 - this interpreter, A34's own script
            [sys.executable, "-I", "-c", a34.EDIT], env={"HOME": str(tmp_path)},
            capture_output=True, text=True,
        )  # fmt: skip

    done = edit()
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")
    was["bridge"]["multi_party"] = False
    text = path.read_text()
    assert tomllib.loads(text) == was and path.stat().st_mode & 0o777 == 0o640
    assert [p.name for p in path.parent.iterdir()] == ["config.toml"]
    assert edit().returncode == 1 and path.read_text() == text


class Rig:
    """The rig's bot and its VMs, stood in for: `!status` and a rollout's plan, worded by
    `kept`; the config and the bridge of zab-test-b, which A34 edits and restarts. `stuck`: a
    bridge that never takes up its config. `refuses`: a rollout or a stop that fails.
    `waiting`: set once a rollout is waited for, whose end never comes."""

    def __init__(self, *, stuck=False, refuses=False, waiting=None):
        self.waiting = waiting
        self.config = self.running = "on"
        self.stuck, self.refuses, self.sent, self.user = stuck, refuses, [], None
        self.kept = {s: {k: kept.Setting(v, False, "P-1") for k, v in kept.DEFAULTS.items()}
                     for s in (a34.A, a34.B)}  # fmt: skip

    def seen(self, slug):
        ran, file = (kept.DEFAULTS | {"multi-party": v} for v in (self.running, self.config))
        vm = {"slug": slug, "bridge": "active", "settings": {"running": ran, "file": file}}
        if slug == a34.A:
            vm = {"slug": slug, "bridge": "stopped", "settings": None}
        return kept.on_vms({"vms": [vm]}, [slug])

    def on_vm(self, server, ip, *argv):
        if argv == a34.AS_AGENT:
            self.config = "off"
        else:
            assert argv == a34.RESTART
            self.running = self.running if self.stuck else self.config
        return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

    async def ask(self, command, pattern, *, within):
        lines = kept.compared(self.seen(command.removeprefix("!status ")), self.kept)
        return {"content": "\n\n".join([*lines, "**Settings** on record (#1147): …"])}

    async def run(self, command, *, phrase):
        self.sent.append(command)
        if self.waiting and command.startswith("!rollout"):
            self.waiting.set()
            await asyncio.sleep(30)  # cancelled at once
        if self.refuses:
            raise AssertionError("the bot refused")
        got = kept.Resolved({a34.B: {}}, {}, ())
        lines = kept.notes({}, got, self.kept, {}, kept.DEFAULTS)
        settings = {"rows": {a34.B: {}}, "defaults": kept.DEFAULTS}
        lines += kept.overwritten(self.seen(a34.B), self.kept, settings, release=RC)
        self.config = self.running = "on"
        return SimpleNamespace(text="\n".join(["**Targets** (1): zab-test-b", *lines])), "✅"


async def walked(monkeypatch, rig, was="running"):
    async def nothing(*args, **kwargs):
        return None

    async def whole(user, message):
        return message["content"]

    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(conftest, "DONE", dict.fromkeys(a34_requires(), True))
    monkeypatch.setattr(settle, "clock", lambda: now[0])
    monkeypatch.setattr(settle, "sleep", sleep)
    for name, stand_in in (
        ("talk", lambda *args: rig), ("on_vm", rig.on_vm), ("whole", whole),
        ("room_for", nothing), ("ssh_answers", nothing),
        ("vm_state", lambda aws, slug: was), ("ip_of", lambda server, slug: "ip"),
    ):  # fmt: skip
        monkeypatch.setattr(a34, name, stand_in)
    monkeypatch.setattr(a30, "vm_state", lambda aws, slug: "running")  # `as_found`'s
    monkeypatch.setattr(a30, "wait_state", nothing)
    await a34.test_a34_a_setting_changed_on_a_vm_is_said(
        scenario=SimpleNamespace(timing=lambda *args: None), tester=None,
        rigged=SimpleNamespace(release=RC), server=None, aws=None, nonce="x",
    )  # fmt: skip


def a34_requires():
    return a34.test_a34_a_setting_changed_on_a_vm_is_said.requires


async def test_the_part_reads_the_bots_own_lines(monkeypatch):
    rig = Rig()
    await walked(monkeypatch, rig)
    assert rig.sent == [f"!rollout {RC} zab-test-b"] and rig.running == rig.config == "on"


async def test_a_part_cut_after_its_edit_writes_the_config_anew(monkeypatch):
    rig = Rig(stuck=True)
    with pytest.raises(AssertionError, match="never said"):
        await walked(monkeypatch, rig)
    assert rig.sent == [f"!rollout {RC} zab-test-b"] and rig.config == "on"
    rig = Rig(stuck=True, refuses=True)
    with pytest.raises(Leftover) as found:
        await walked(monkeypatch, rig)
    assert "zab-test-b's config: AssertionError: the bot refused" in str(found.value)
    assert "never said" in found.value.after
    assert found.value.what == a34.A34_LEFT and not found.value.stops  # not A30's words


@pytest.mark.parametrize("refuses", [False, True])
async def test_an_interrupt_in_the_clean_up_still_stops_the_vm(monkeypatch, refuses):
    """As in A30's (#1430): the wait for the rollout that writes the config anew is cancelled,
    and zab-test-b, found stopped, is still stopped. Where that fails, the `Leftover` in the
    cancel's place says what A34 may have left, and ends the run."""
    rig = Rig(stuck=True, refuses=refuses, waiting=asyncio.Event())
    out = await cancelled(walked(monkeypatch, rig, was="stopped"), rig.waiting)
    assert rig.sent == [f"!rollout {RC} zab-test-b", "!stop zab-test-b"]
    said = isinstance(out, Leftover) and out.stops and out.what == a34.A34_LEFT
    assert said if refuses else isinstance(out, asyncio.CancelledError), out
