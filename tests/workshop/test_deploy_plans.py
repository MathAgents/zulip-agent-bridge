"""deploy.sh's check of the plans in flight (docs/ADMIN.md §2.4 step 6; #989), in the deploy rig
(`test_adminserver_deploy`): the server's `state.db` is a real one, its plans made through
`PlanStore` and its approvals in each state a restart reaches (`admin.flights`), and held open
by this process as the running bot holds it. An upgrade waits for a plan applying or approved,
then refuses, changing nothing; it names the plans pending or being planned and goes on;
`--interrupt-plans` goes on and the deploy record keeps why; in-band, the bot's own lock
decides, and the check is left out."""

import json
import pathlib
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from admin.flights import each_state, month_end_run, server_plan
from workshop.test_adminserver_deploy import (
    DEPLOY,
    _tools_missing,
    finished,
    refused,
    server_half,
    systemctl_log,
)
from workshop.test_adminserver_deploy import bootstrapped as bootstrapped  # the fixtures
from workshop.test_adminserver_deploy import index as index
from workshop.test_adminserver_deploy import rig as rig
from workshop.test_adminserver_deploy import server as server
from zab.admin import inflight, librestart
from zab.admin.plans import PlanStore

pytestmark = [
    pytest.mark.skipif(bool(_tools_missing()), reason=_tools_missing() or "ok"),
    pytest.mark.deploy_rig,  # a pull request runs it in CI's rigs (3.12, …) jobs (#988)
]
REFUSED = (
    r"a plan is applying or approved, or state\.db can't be read \(above\): nothing was "
    r"deployed\. Deploy again once its result is posted, or, for a plan that is stuck, with "
    r"--interrupt-plans REASON"
)


def state_dir(rig) -> pathlib.Path:
    return rig.prefix / "var/lib/zab-admin"


@pytest.fixture
def bot(server):
    """The server's state.db, open as its running bot holds it."""
    store = PlanStore(state_dir(server) / "state.db", ttl_minutes=10, floor=0)
    yield store
    store.close()


def unchanged(rig, log, kept: str | None = None) -> None:
    """The server as a deploy refused before the switch leaves it: v0.3.0 current, no record, no
    unit touched, and no other release but `kept`, one refused after its build, which stays
    finished and marked, for the deploy again to use as it is (#1464)."""
    assert rig.current().endswith("v0.3.0")
    assert rig.releases() == sorted(["v0.3.0", *([kept] if kept else [])])
    assert kept is None or finished(rig, kept) == rig.git("rev-parse", f"{kept}^{{commit}}")
    assert [r["event"] for r in rig.records()] == ["bootstrap"] and not log.exists()


@pytest.mark.parametrize("which", ["applying", "approved", "month-end run", "server plan"])
def test_a_plan_applying_or_approved_refuses_the_upgrade(server, bot, which):
    log = systemctl_log(server)
    if which == "month-end run":
        month_end_run(bot)
        named = "P-1, applying on harvard-2026's bot (a month-end run) for 0 min"
    elif which == "server plan":
        server_plan(bot)
        named = "P-1, applying on the server's bot (!new-workshop) for 0 min"
    else:
        made = each_state(bot)
        if which == "approved":
            bot.finish(made["applying"].id, True)
        named = f"{made[which].name}, {which} on harvard-2026's bot (!stop) for 0 min"
    server.release("v0.3.1")
    result = server.deploy("v0.3.1", "--plan-wait", "0")
    refused(result, REFUSED)
    assert f"  {named}: the deploy refuses until it has ended." in result.stderr
    unchanged(server, log, kept="v0.3.1")


def test_plans_pending_or_being_planned_are_named_and_the_upgrade_goes_on(server, bot):
    made = each_state(bot)
    bot.finish(made["applying"].id, True)
    bot.begin_apply(made["approved"].id, made["approved"].hash)
    bot.finish(made["approved"].id, False)
    server.release("v0.3.1")
    result = server.deploy("v0.3.1")
    assert result.returncode == 0, result.stderr
    assert server.current().endswith("v0.3.1")
    said = result.stderr
    assert "  P-1, being planned on harvard-2026's bot (!stop) for 0 min: the bots' restart" in said
    assert "  P-2, pending on harvard-2026's bot (!stop) for 0 min: it stays pending, but " in said
    assert said.index("The plans in flight on the bots:") < said.index("current is v0.3.1")
    assert "interrupt_plans" not in server.records()[-1]


def test_with_nothing_in_flight_it_says_so(server, bot):
    server.release("v0.3.1")
    result = server.deploy("v0.3.1")
    assert result.returncode == 0, result.stderr
    assert "No plan is in flight on the bots.\n" in result.stderr


def checker_runs(where: pathlib.Path) -> bool:
    """Whether `python -m zab.admin.inflight --state-dir WHERE …` runs now."""
    for proc in pathlib.Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            argv = (proc / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if b"zab.admin.inflight" in argv and str(where).encode() in argv:
            return True
    return False


def test_the_upgrade_waits_for_the_apply_to_end(server, bot):
    """The plans end while the check waits: the upgrade goes on, the plan's result unharmed."""
    made = each_state(bot)
    server.release("v0.3.1")
    with ThreadPoolExecutor(1) as pool:
        deploying = pool.submit(server.deploy, "v0.3.1", "--plan-wait", "1")
        for _ in range(1200):  # the build first: a few seconds, 120 s at most
            if checker_runs(state_dir(server)) or deploying.done():
                break
            time.sleep(0.1)
        time.sleep(0.5)  # well into its wait
        bot.finish(made["applying"].id, True)
        bot.begin_apply(made["approved"].id, made["approved"].hash)
        bot.finish(made["approved"].id, True)
        result = deploying.result(timeout=120)
    assert result.returncode == 0, result.stderr
    assert server.current().endswith("v0.3.1")
    assert (
        "Waiting for P-3, approved on harvard-2026's bot (!stop) for 0 min; P-4, applying on "
        "harvard-2026's bot (!stop) for 0 min: at most 1 min more (--plan-wait)."
    ) in result.stderr
    assert "Still applying" not in result.stderr
    assert bot.get(made["applying"].id).state == "done"


@pytest.mark.parametrize(
    "restart", ["done", "zab-waker.service", "zab-admin-bot.service", "the units", "the record"]
)
def test_a_bot_that_holds_is_asked_to_and_the_upgrade_goes_on_once_it_does(server, bot, restart):
    """#1298: the server half's check is `--hold`: a running bot that answers holds (here
    `librestart.Holds`'s locks and answers, from this process, beside the `bot` fixture's
    store) holds every approval from then to the restart, and the upgrade goes on once it says
    it is quiet. #1337: the request bears the run's own ID, which its clean-up withdraws, on
    any way out: a no-op after a restart, whose stop removes it, and the end of a hold whose
    restart never came, here another unit that fails to restart (the stand-in, which no restart
    stops, would hold on). A bot whose own restart failed may still run: its hold is kept, to
    its time, for the restart by hand (#1344's Codex); so is it when the units failed to install
    after the switch, the bot not restarted at all (round 4), and when anything else fails from
    the switch on, here the deploy record's append (#1356 item 5): the last line then says until
    when the bots refuse approvals at least, and the one command that ends it: the check, which
    takes this deploy's hold over, then the restart (item 7; #1380's review, round 1; #1422). No
    line restarts the bot without the check before it. Five deploys, each a build: the clean-up
    runs in deploy.sh alone."""
    state = state_dir(server)
    if restart == "the record":  # its append fails, after the switch, before the units
        record = server.opt / "deploys.jsonl"
        record.unlink(missing_ok=True)
        record.mkdir()
    elif restart == "the units":  # as test_units_that_fail_to_install_after_the_switch_…
        dropins = server.prefix / "etc/systemd/system/caddy.service.d"
        shutil.rmtree(dropins)
        dropins.write_text("not a directory")  # install -D can't make it one
    elif restart != "done":  # its restart fails; and it says if a request was there then
        stub = server.tmp / "bin" / "systemctl-fails"
        stub.write_text(
            f'#!/bin/sh\n[ "$*" != "restart {restart}" ] && exit 0\n'
            f'[ ! -e "{state}/hold-request" ] || echo held >>"{server.tmp}/held-at-restart"\n'
            "exit 1\n"
        )
        stub.chmod(0o755)
        server.env["ZAB_DEPLOY_SYSTEMCTL"] = str(stub)
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    holds.capable()  # its locks: the check takes this bot for one that holds (#1325's Codex)
    holds._answer("", False)
    server.release("v0.3.1")
    try:
        with ThreadPoolExecutor(1) as pool:
            deploying = pool.submit(server.deploy, "v0.3.1")
            for _ in range(1200):  # the build first: a few seconds, 120 s at most
                if (state / "hold-request").exists() or deploying.done():
                    break
                time.sleep(0.1)
            rid = json.loads((state / "hold-request").read_text())["id"]
            holds._answer(rid, True)
            result = deploying.result(timeout=120)
    finally:
        holds.close()
    assert re.fullmatch(r"[0-9a-f]{16}", rid)  # deploy.sh's own (`--id`)
    assert (result.returncode == 0) is (restart == "done"), result.stderr
    assert server.current().endswith("v0.3.1")
    assert "restart them now (#1298)" in result.stderr
    assert "the check without a hold" not in result.stderr
    kept = restart in ("zab-admin-bot.service", "the units", "the record")
    assert ("The bots' hold for this restart is withdrawn." in result.stderr) is not kept
    assert (state / "hold-request").exists() is kept
    if restart == "the record":  # its recovery: the line to add, then the units' (Codex)
        assert "but its record is not in" in result.stderr, result.stderr[-2000:]
        assert re.search(  # the append again, under the deploy lock (#1422 item 1c)
            r"(?m)^  sudo flock \S+/run/zab-admin-deploy\.lock bash -c 'f=\S+/deploys\.jsonl; .*"
            r"' bash '\{\"ts\":.*\"event\":\"upgrade\".*'$",
            result.stderr,
        )
        assert "but its units were not installed" in result.stderr
    checked_only(result.stderr)  # no line restarts the bot without the check (review, round 1)
    if restart == "zab-waker.service":  # after the bot's: its request already gone (#1380's
        assert not (server.tmp / "held-at-restart").exists()  # Codex)
    last = result.stderr.strip().splitlines()[-1]
    told = KEPT_LINE.fullmatch(last)
    assert bool(told) is kept, last
    if told:  # the time is never past the request's own: its minute or the one before
        assert told["id"] == rid, last
        until = json.loads((state / "hold-request").read_text())["until"]
        said = time.gmtime(until)
        early = (said.tm_hour * 60 + said.tm_min - int(told["h"]) * 60 - int(told["m"])) % 1440
        assert early in (0, 1), (told[0], time.strftime("%H:%M:%S", said))


def test_a_check_without_a_hold_gives_the_same_line(server, bot):
    """#1380's Codex, and its review, round 1: a running bot that holds nothing (no
    `hold.capable`: a release before #1298) makes the check run without a hold, exit 0, no
    request. A run that then stops after the switch, here at the deploy record, ends with the
    same last line as any: its check finds no request of its ID to take over, and checks as the
    running bot allows. A deploy's build."""
    record = server.opt / "deploys.jsonl"
    record.unlink(missing_ok=True)
    record.mkdir()  # its append fails, after the switch
    server.release("v0.3.1")
    result = server.deploy("v0.3.1")
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), result.stderr
    assert "the check without a hold" in result.stderr
    assert KEPT_LINE.fullmatch(result.stderr.strip().splitlines()[-1]), result.stderr[-600:]
    checked_only(result.stderr)
    assert not (state_dir(server) / "hold-request").exists()


#: A kept hold's last line, from the switch on (#1356 item 7; #1380's review, round 1): the
#: check, which takes this deploy's hold over (#1422), then the restart, the command whole at
#: the line's end
KEPT_LINE = re.compile(
    r"The bots' restart is left to you \(this deploy's hold, if it still stands, ends at its "
    r"time, not before (?P<h>\d\d):(?P<m>\d\d)Z, or with this command\): once the deploy is "
    r"finished as the lines above say, run on the server: sudo -u zab-admin "
    r"\S+/current/\.venv/bin/python -I -B -m zab\.admin\.inflight --hold --replace "
    r"(?P<id>[0-9a-f]{16}) --wait 900 >/dev/null && sudo systemctl restart zab-admin-bot\.service"
)


def checked_only(said: str) -> None:
    """No line of `said` gives the deployer the bot's restart (`sudo systemctl restart …`)
    unless the check holds the bots first, in the same line, before it (#1380's review, round
    1). The run's own restart, after its own check, is no line to paste."""
    for line in said.splitlines():
        if re.search(r"sudo systemctl restart\b.*\bzab-admin-bot\.service", line):
            check = line.find("-m zab.admin.inflight --hold ")
            assert 0 <= check < line.index("sudo systemctl restart"), line


def held_deploy(server, stub: str | None = None, name: str = "systemctl") -> tuple:
    """`deploy.sh v0.3.1` under a running bot that holds, answering `held` to its request (as
    the parametrized test above), with `stub` for the command `name`: its result, its ID."""
    state = state_dir(server)
    if stub is not None:
        path = server.tmp / "bin" / f"{name}-stub"
        path.write_text(stub)
        path.chmod(0o755)
        if name == "systemctl":
            server.env["ZAB_DEPLOY_SYSTEMCTL"] = str(path)
        else:  # first on the rig's PATH
            path.rename(server.tmp / "bin" / name)
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    holds.capable()
    holds._answer("", False)
    server.release("v0.3.1")
    try:
        with ThreadPoolExecutor(1) as pool:
            deploying = pool.submit(server.deploy, "v0.3.1")
            for _ in range(1200):  # the build first: a few seconds, 120 s at most
                if (state / "hold-request").exists() or deploying.done():
                    break
                time.sleep(0.1)
            rid = json.loads((state / "hold-request").read_text())["id"]
            holds._answer(rid, True)
            result = deploying.result(timeout=120)
    finally:
        holds.close()
    return result, rid


def test_a_signal_just_after_the_switch_keeps_the_release_and_the_hold(server, bot):
    """#1380's Codex, round 2: SIGTERM to the server half right after the switch's rename,
    before what follows it: its EXIT trap finds `current` on the new release, so it keeps that
    release's directory and the hold, and ends with the kept hold's line. A deploy's build."""
    real = shutil.which("mv")
    result, rid = held_deploy(server, (
        f'#!/bin/sh\n{real} "$@" || exit $?\n'
        'case "$*" in *current.new*) kill -TERM "$PPID" ;; esac\n'
    ), name="mv")  # fmt: skip
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), result.stderr
    assert (server.opt / "releases" / "v0.3.1" / ".venv").is_dir()
    assert (state_dir(server) / "hold-request").exists()
    assert "The bots' hold for this restart is withdrawn." not in result.stderr
    assert "but its record is not in" in result.stderr  # what is left (round 3)
    assert "but its units were not installed" in result.stderr
    said = [line for line in result.stderr.strip().splitlines() if line != "Terminated"]
    told = KEPT_LINE.fullmatch(said[-1])  # the rig's shell then reports the signal
    assert told and told["id"] == rid, said[-1]
    checked_only(result.stderr)


def test_admin_gives_the_kept_holds_line_as_deploy_sh_says_it(tmp_path, monkeypatch):
    """#1356 item 7: ADMIN §2.4 step 6 gives the line a deploy that stops after the switch ends
    with, as `kept_note` writes it, its time and the request's ID standing in: one line, since
    #1380's review, round 1, and `--interrupt-plans`' own since #1422 (N4). Each one's check's
    arguments are this release's `inflight`'s: with no bot and no hold, it passes (#1422)."""
    text = DEPLOY.read_text(encoding="utf-8")
    body = re.search(r"\nkept_note\(\) \{\n(.*?)\n\}\n", text, re.DOTALL)
    assert body, "kept_note"
    module = re.search(r"local m=(\S+) ", body[1])
    assert module and module[1] == "zab.admin.inflight"  # not a run of the check (INFLIGHT_RE)
    lines = re.findall(r'note "([^"]+)"', body[1])
    admin = (DEPLOY.parents[2] / "docs/ADMIN.md").read_text(encoding="utf-8")
    assert len(lines) == 2  # a hold kept, and --interrupt-plans' (#1422, N4)
    for line in lines:
        said = (
            line.replace("$m ", f"{module[1]} ")
            .replace("$by", "<HH:MM>Z")
            .replace("$OPT", "/opt/zab-admin")
            .replace("$KEPT", "<ID>")
        )
        assert "$" not in said and f"`{said}`" in admin, said
    monkeypatch.setattr(inflight.signal, "signal", lambda *args: None)  # this process's own
    for line in lines:  # both: the kept line's `--replace` too (#1456's Codex, round 4)
        (args,) = re.findall(r" -m \$m (.*?) >/dev/null && sudo systemctl restart ", line)
        argv = [*args.replace("$KEPT", "0123456789abcdef").split(), "--state-dir", str(tmp_path)]
        assert inflight.main(argv) == 0, line  # (#1452's Codex, round 2)


def test_a_hold_refused_is_named_so_not_as_a_plan(server, bot):
    """#1337: the check refuses for the hold's own sake, here another check's granted hold, which
    lasts: exit 3, and deploy.sh's last line says the hold, not "a plan is applying or
    approved"; the other check's request stays, and nothing changed. A deploy's build: its
    refusal comes from the check it runs after."""
    log, state = systemctl_log(server), state_dir(server)
    holds = librestart.Holds(SimpleNamespace(paths=SimpleNamespace(state=str(state))))
    holds.capable()
    given = json.dumps({"version": 1, "id": "a" * 16, "until": time.time() + 600})
    (state / "hold-request").write_text(given)
    holds._answer("a" * 16, True)
    server.release("v0.3.1")
    try:
        result = server.deploy("v0.3.1")
    finally:
        holds.close()
    refused(result, re.escape(
        "the bots' hold for the restart was refused, or ended before it (above): nothing was "
        "deployed. Deploy again as that line says"
    ))  # fmt: skip
    assert "The bots hold every workshop's approvals for another check's restart" in result.stderr
    assert "a plan is applying or approved" not in result.stderr
    assert (state / "hold-request").read_text() == given
    unchanged(server, log, kept="v0.3.1")


def test_interrupt_plans_goes_on_and_the_record_keeps_why(server, bot):
    """For a plan that is stuck: no wait; the plans it cuts and the reason are in the deploy
    record, which the bot copies into the audit log."""
    each_state(bot)
    server.release("v0.3.1")
    why = "P-4 stuck since 10:00 (its VM hangs); see #989 @ 10:05"
    result = server.deploy("v0.3.1", "--plan-wait", "5", "--interrupt-plans", why)
    assert result.returncode == 0, result.stderr
    assert "  P-4, applying on harvard-2026's bot (!stop) for 0 min: the deploy interrupts it." in (
        result.stderr
    )
    record = server.records()[-1]
    assert (record["event"], record["version"]) == ("upgrade", "v0.3.1")
    assert (record["interrupt_plans"], record["interrupted"]) == (why, "P-1 P-3 P-4")


def test_a_bot_that_doesnt_run_leaves_nothing_in_flight(server, bot):
    """Its rows are its next start's to mark: a hand deploy that brings a failed bot back is
    never held by them."""
    each_state(bot)
    bot.close()
    server.release("v0.3.1")
    result = server.deploy("v0.3.1", "--plan-wait", "0")
    assert result.returncode == 0, result.stderr
    assert "No bot holds state.db (zab-admin-bot.service is stopped" in result.stderr


def test_in_band_the_bots_lock_decides(server, bot):
    """`!upgrade-server`'s own plan applies while its apply helper runs the server half, and the
    bot holds every workshop's lock: the check is left out."""
    server_plan(bot)  # its own plan, as it applies
    server.release("v0.3.1")
    flags = ["--base", "v0.3.0", "--diff-sha256", "a" * 64, "--in-band", "P-1"]
    result = server_half(server, "v0.3.1", *flags)
    assert result.returncode == 0, result.stderr
    assert "in flight" not in result.stderr and server.current().endswith("v0.3.1")


def test_a_check_that_fails_refuses_but_for_interrupt_plans(server, bot):
    """A state.db that can't be read: refused; with --interrupt-plans, on, its record saying
    the plans it cut are unknown."""
    (state_dir(server) / "state.db").write_bytes(b"not a database" * 100)
    server.release("v0.3.1")
    refused(server.deploy("v0.3.1", "--plan-wait", "0"), REFUSED)
    result = server.deploy("v0.3.1", "--interrupt-plans", "state.db is broken")
    assert result.returncode == 0, result.stderr
    assert "state.db can't be read (DatabaseError: file is not a database)" in result.stderr
    assert "The plans check failed (above): going on, as --interrupt-plans says." in result.stderr
    record = server.records()[-1]  # never "": that would say the restart cut none (B1)
    assert (record["interrupt_plans"], record["interrupted"]) == ("state.db is broken", "unknown")


#: The server half's run of the check, which a release from before #989 lacks.
CHECK_CALL = '"$REL/.venv/bin/python" -I -B -m zab.admin.inflight'


def without_the_module(repo: pathlib.Path) -> None:
    (repo / "src/zab/admin/inflight.py").unlink()


def without_the_call(repo: pathlib.Path) -> None:
    """The server half never runs the check: `true`, given its arguments, prints no plan."""
    path = repo / "workshop/adminserver/deploy.sh"
    text = path.read_text()
    assert text.count(CHECK_CALL) == 1 and text.count("-m zab.admin.inflight") == 1
    path.write_text(text.replace(CHECK_CALL, "true"))


def with_the_call_in_a_comment(repo: pathlib.Path) -> None:
    """The server half never runs the check, but a comment still names it (Codex on #1289)."""
    without_the_call(repo)
    path = repo / "workshop/adminserver/deploy.sh"
    text = path.read_text().replace("\nserver_main() {\n", "\nserver_main() {\n  # once ran "
                                    f"{CHECK_CALL} --state-dir \"$VAR\"\n", 1)  # fmt: skip
    assert text.count("-m zab.admin.inflight") == 1
    path.write_text(text)


def with_the_call_quoted(repo: pathlib.Path) -> None:
    """The server half runs `-m 'zab.admin.inflight'`, which is the same (Codex on #1289)."""
    path = repo / "workshop/adminserver/deploy.sh"
    text = path.read_text()
    quoted = CHECK_CALL.replace("-m zab.admin.inflight", "-m  'zab.admin.inflight'")
    assert text.count(CHECK_CALL) == 1
    path.write_text(text.replace(CHECK_CALL, quoted))


def without_the_check(repo: pathlib.Path) -> None:
    """A release from before #989: no `zab.admin.inflight`, and a server half that never runs
    it (0.2.20 and older)."""
    without_the_module(repo)
    without_the_call(repo)


@pytest.mark.parametrize("flag", [["--plan-wait", "5"], ["--interrupt-plans", "why"]])
def test_a_release_without_the_check_refuses_its_options(server, flag):
    """Review of #1034, B2: a downgrade's target, say, runs its own server half, which has no
    check: it would refuse `--plan-wait`, and never see `--interrupt-plans`. Refused before
    anything reaches the server."""
    log = systemctl_log(server)
    server.release("v0.3.1", edit=without_the_check)
    refused(
        server.deploy("v0.3.1", *flag),
        r"v0\.3\.1 has no check of the plans in flight \(#989\): it takes neither --plan-wait "
        r"nor --interrupt-plans",
    )
    unchanged(server, log)


def test_a_release_without_the_check_says_to_run_the_running_ones_first(server):
    """#1055: the running release's check, which BOOTSTRAP §13.4 gives, not a `!plans` round."""
    server.release("v0.3.1", edit=without_the_check)
    result = server.deploy("v0.3.1")
    note = (
        "Note: v0.3.1 has no check of the plans in flight (#989): its deploy restarts the bots "
        "whatever they apply. Run the running release's check on admin.test first, just before "
        "the deploy (BOOTSTRAP §13.4, #1055)."
    )
    assert note in result.stderr
    # before the prompt (this rig's release is today's code but for the check, and its selfcheck
    # then fails, since `planning` imports the module; a release from before #989 has neither)
    assert result.stderr.index(note) < result.stderr.index("Type v0.3.1 to deploy it")
    assert "in flight on the bots" not in result.stderr


def test_a_release_with_the_check_has_no_such_note(server, bot):
    server.release("v0.3.1")
    result = server.deploy("v0.3.1")
    assert result.returncode == 0 and "has no check of the plans in flight" not in result.stderr


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (without_the_module, r"v0\.3\.1 is broken: its deploy\.sh runs zab\.admin\.inflight "
                             r"\(#989\), which it lacks, so its server half would refuse every "
                             r"deploy \(#1039\)"),
        (without_the_call, r"v0\.3\.1 is broken: it has zab\.admin\.inflight \(#989\), which its "
                           r"deploy\.sh never runs \(#1039\)"),
        (with_the_call_in_a_comment, r"v0\.3\.1 is broken: it has zab\.admin\.inflight \(#989\), "
                                     r"which its deploy\.sh never runs \(#1039\)"),
    ],
)  # fmt: skip
@pytest.mark.parametrize("flag", [[], ["--plan-wait", "5"]])
def test_a_release_with_the_check_or_its_module_alone_is_refused(server, edit, why, flag):
    """#1039 (#1034's re-review, N2): the laptop decides by the target's own deploy.sh, which
    runs the module. A target whose deploy.sh runs it but which lacks it would be taken for one
    with the check, and its server half would then refuse every deploy (`No module named
    zab.admin.inflight`); one with the module alone, for one without. Either is broken, and
    refused before anything reaches the server, with or without the check's options."""
    log = systemctl_log(server)
    server.release("v0.3.1", edit=edit)
    refused(server.deploy("v0.3.1", *flag), why)
    unchanged(server, log)


def test_a_quoted_run_of_the_check_counts(server, bot):
    """Codex on #1289: the probe takes the call as the shell does, quoted or not, with any
    space before it; only an uncommented one counts (above)."""
    server.release("v0.3.1", edit=with_the_call_quoted)
    result = server.deploy("v0.3.1", "--plan-wait", "0")
    assert result.returncode == 0, result.stderr
    assert "No plan is in flight on the bots." in result.stderr and "is broken" not in result.stderr


@pytest.mark.parametrize(
    ("flags", "why"),
    [
        (["--plan-wait", "121"], "--plan-wait: minutes, from 0 to 120: 121"),
        (["--plan-wait", "05"], "--plan-wait: minutes, from 0 to 120: 05"),
        (["--plan-wait", ""], "--plan-wait needs a value"),
        (["--interrupt-plans", 'a "quote"'], "--interrupt-plans: a reason of letters"),
        (["--interrupt-plans", " lead"], "--interrupt-plans: a reason of letters"),
        (["--interrupt-plans", "x" * 201], "--interrupt-plans: a reason of letters"),
        (["--interrupt-plans", "a\nb"], "--interrupt-plans: a reason of letters"),
        (["--wheel", "--plan-wait", "5"], "--wheel goes alone"),
        (["--wheel", "--interrupt-plans", "x"], "--wheel goes alone"),
    ],
)
def test_the_laptop_refuses_a_bad_value_or_a_deploy_without_a_restart(server, flags, why):
    log = systemctl_log(server)
    server.release("v0.3.1")
    refused(server.deploy("v0.3.1", *flags), why)
    unchanged(server, log)


def test_neither_goes_with_a_review_or_a_bootstrap(rig):
    rig.release("v0.3.0")
    where = ["--repo", rig.repo, "--etc", rig.etc, "--out", rig.tmp / "out"]
    for flag, value in (("--plan-wait", "5"), ("--interrupt-plans", "why")):
        done = rig.run("bash", DEPLOY, *where, "--review", "HEAD", flag, value)
        refused(done, "--plan-wait and --interrupt-plans go with a deploy, not --review")
        refused(rig.deploy("v0.3.0", "--bootstrap", flag, value), "a bootstrap has no plan")
    assert rig.current() is None


@pytest.mark.parametrize(
    ("flags", "reason"),
    [
        (["--plan-wait", "121"], None),
        (["--plan-wait", "5", "--in-band", "P-1"], None),
        (["--plan-wait", "5", "--build-wheel"], None),
        ([], "a\x1b]0;x\x07"),
        (["--in-band", "P-1"], "a reason"),
    ],
)
def test_the_server_half_checks_them_again(server, bot, flags, reason):
    server.release("v0.3.1")

    def with_reason(payload):
        if reason is not None:
            (payload / "interrupt-plans").write_text(reason + "\n")

    flags = [*flags, *(["--base", "v0.3.0", "--diff-sha256", "a" * 64] if "--in-band" in flags
                       else [])]  # fmt: skip
    refused(server_half(server, "v0.3.1", *flags, edit=with_reason), "bad arguments")
    assert server.current().endswith("v0.3.0") and server.releases() == ["v0.3.0"]


def test_a_signal_during_the_restart_gives_the_units_left(server, bot):
    """#1380's Codex, round 4: SIGTERM to the server half during the units' restart, here the
    collector's, after the bot's: a rerun is refused, so its clean-up gives the restart of the
    units not yet restarted. The bot's restart withdrew the hold already. A deploy's build."""
    result, _ = held_deploy(server, (
        '#!/bin/sh\nif [ "$*" = "restart zab-admin-collector.service" ]; then\n'
        '  kill -TERM "$PPID"\nfi\nexit 0\n'
    ))  # fmt: skip
    said = result.stderr
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), said[-1500:]
    assert "but its units' restart was cut: run on the server:" in said, said[-1500:]
    assert re.search(
        r"(?m)^  sudo systemctl restart zab-admin-collector\.service zab-console\.service "
        r"zab-waker\.service$",
        said,
    ), said[-1500:]
    assert "The bots' hold for this restart is withdrawn." in said  # at the bot's own restart
    assert not (state_dir(server) / "hold-request").exists()


def test_a_signal_during_the_records_mode_never_adds_it_twice(server, bot):
    """#1380's Codex, round 4: SIGTERM to the server half while it sets the record's mode, the
    line already added: its clean-up finds the line there, so it gives `chmod` alone, never the
    append, then the units' install. A deploy's build."""
    real = shutil.which("chmod")
    result, _ = held_deploy(server, (
        f'#!/bin/sh\n{real} "$@" || exit $?\n'
        'case "$*" in *deploys.jsonl*) kill -TERM "$PPID" ;; esac\n'
    ), name="chmod")  # fmt: skip
    said = result.stderr
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), said[-1500:]
    records = [r for r in server.records() if r.get("version") == "v0.3.1"]
    assert len(records) == 1, records
    assert "is current and recorded, but" in said and "  sudo chmod 0644 " in said
    assert "| sudo tee -a" not in said  # never the append again
    assert "but its units were not installed" in said
    checked_only(said)


def test_a_signal_before_the_bots_restart_leaves_it_to_the_last_line(server, bot):
    """#1380's Codex, round 8, and its review, round 1: SIGTERM to the server half during the
    restart of a unit before the bot's, here the IMDS rule's. The units left are given without
    the bot, whose restart the last line gives, after the check that takes this deploy's hold
    over. A deploy's build."""
    result, rid = held_deploy(server, (
        '#!/bin/sh\nif [ "$*" = "restart zab-admin-imds.service" ]; then\n'
        '  kill -TERM "$PPID"\nfi\nexit 0\n'
    ))  # fmt: skip
    said = [line for line in result.stderr.strip().splitlines() if line != "Terminated"]
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), result.stderr
    assert "but its units' restart was cut: run on the server:" in result.stderr, said[-4:]
    left = [line for line in said if line.startswith("  sudo systemctl restart ")]
    assert left and "zab-admin-imds.service" in left[-1], said[-4:]
    assert "zab-admin-bot.service" not in left[-1], left[-1]
    assert (state_dir(server) / "hold-request").exists()
    told = KEPT_LINE.fullmatch(said[-1])
    assert told and told["id"] == rid, said[-1]
    checked_only(result.stderr)


def test_in_band_a_signals_lines_leave_the_bot_out(server, bot):
    """#1380's Codex (7483933157, its second P1, the "must not ship" class): an in-band server
    half cut by SIGTERM during a unit's restart before the bot's, here the IMDS rule's. In-band
    the bot restarts itself once it has posted the result (#569), so the units left are given
    without it: a direct restart of the bot then could cut what it took since. A deploy's
    build."""
    server_plan(bot)  # its own plan, as it applies
    server.release("v0.3.1")
    stub = server.tmp / "bin" / "systemctl-in-band"
    stub.write_text(
        '#!/bin/sh\nif [ "$*" = "restart zab-admin-imds.service" ]; then\n'
        '  kill -TERM "$PPID"\nfi\nexit 0\n'
    )
    stub.chmod(0o755)
    server.env["ZAB_DEPLOY_SYSTEMCTL"] = str(stub)
    flags = ["--base", "v0.3.0", "--diff-sha256", "a" * 64, "--in-band", "P-1"]
    result = server_half(server, "v0.3.1", *flags)
    assert result.returncode != 0 and server.current().endswith("v0.3.1"), result.stderr
    assert "but its units' restart was cut: run on the server:" in result.stderr
    left = [x for x in result.stderr.splitlines() if x.startswith("  sudo systemctl restart ")]
    assert left and "zab-admin-imds.service" in left[-1], result.stderr[-800:]
    after = result.stderr.split("restart was cut")[-1].splitlines()  # its enable alone (#1422)
    assert not [x for x in after if "systemctl restart" in x and "zab-admin-bot.service" in x]
    checked_only(result.stderr)


def deploy_function(name: str) -> str:
    """The shell function `name` as deploy.sh defines it (as #1378's trap tests take theirs), on
    one line or several."""
    (body,) = re.findall(rf"^{name}\(\) \{{(?: [^\n]*\}}\n|[^\n]*\n.*?^\}}\n)",
                         DEPLOY.read_text(), re.S | re.M)  # fmt: skip
    return body


def test_a_signal_right_after_the_bots_restart_never_names_it(tmp_path):
    """#1380's Codex, round 9 (its first P1, the "must not ship" class): a signal in the instant
    after `restarted_bot`, before the next unit's `LEFT=`. No command runs there, so no stand-in
    can land in it: `restarted_bot` and then the EXIT trap run as deploy.sh defines them, on
    the state a restart of the bot that went leaves. The units left are given without the bot,
    which takes approvals again: a direct restart of it then could cut what it took. Before the
    fix, `LEFT` still began with the bot and `KEPT` was empty, and the line named it."""
    rel = tmp_path / "releases" / "v0.3.1"
    rel.mkdir(parents=True)
    (tmp_path / "current").symlink_to(rel)
    script = (
        "set -euo pipefail\n"
        'note() { printf "%s\\n" "$*"; }\n'
        'inflight() { echo "inflight $*"; }\n'
        'kept_note() { echo "kept_note"; }\n'
        "end_build_processes() { :; }\n"
        'rm() { echo "rm $*"; }\n'
        f"OPT={tmp_path} REL={rel} V=v0.3.1 PHASE=restart HELD='' KEPT=0123456789abcdef\n"
        "IN_BAND='' BUILDING='' WHEEL_BUILD='' WORK=''\n"
        "PER_CONNECTION=' zab-archive-check.socket '\n"
        "LEFT=(zab-admin-bot.service zab-admin-collector.service zab-console.service "
        "zab-waker.service)\n"
        + deploy_function("restarted_bot")
        + deploy_function("restart_notes")
        + deploy_function("stops_service")
        + deploy_function("but_the_bot")
        + deploy_function("server_cleanup")
        + "restarted_bot\nserver_cleanup\n"
    )
    done = subprocess.run(  # noqa: S603 - a fixed script, its values from this test
        ["/bin/bash", "-c", script], env={"PATH": "/usr/bin:/bin"},
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 0 and done.stderr == "", done.stderr
    assert done.stdout == (
        "inflight --withdraw 0123456789abcdef\n"
        f"v0.3.1 is installed and {tmp_path}/current points to it, but its units' restart was "
        "cut: run on the server:\n"
        "  sudo systemctl enable zab-admin-collector.service zab-console.service "
        "zab-waker.service\n"
        "  sudo systemctl restart zab-admin-collector.service zab-console.service "
        "zab-waker.service\n"
        "rm -rf -- /nonexistent\n"
    ), done.stdout


def test_the_restart_phase_starts_with_every_unit_left():
    """#1380's review, N2 (and Codex's P2 on `e554c7bf`): a signal between `PHASE=restart` and
    the loop's first `LEFT=` gave the clean-up's `run on the server:` with no unit. No command
    runs there, so the shape is checked: `PHASE=restart` is set once, in `restart()`, in the
    same assignment that gives `LEFT` every unit, before the loop."""
    text = DEPLOY.read_text()
    assert len(re.findall(r"PHASE=restart\b", text)) == 1
    body = deploy_function("restart")
    head = body[: body.index("  for i in ")]
    assert re.search(r'^  LEFT=\("\$\{units\[@\]\}"\) PHASE=restart\b', head, re.M), head
