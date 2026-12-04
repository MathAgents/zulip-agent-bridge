"""`!upgrade-files` on the `[global]` bot (#993's design §5; docs/ADMIN.md §1.6): its grammar,
its action, `files_host_url` in admin.toml, and its plan in the deploy class. The script itself,
`workshop/admin/upgrade_files.py`, has its own tests (`tests/workshop/test_upgrade_files.py`)."""

import posixpath
import re

import pytest

from zab.admin import planning, upgradefiles
from zab.admin.actions import DRY_RUN, ActionError, Layout
from zab.admin.config import AdminConfigError, parse_admin_config
from zab.admin.grammar import Command, Context, Rejected, Roster, parse
from zab.admin.plans import DONE, PENDING

from .botkit import ADMINS_CH, ALICE, DEE, DREW, GLOBAL, HARVARD, OLGA, incoming, make_site
from .test_admin_newworkshop import DoneRunner
from .test_admin_planning import LATE, bot_of, posts, request, settle

URL = "https://files.example.org"
EXTRA = f'console_url = "https://admin.example.org"\nfiles_host_url = "{URL}"\n'
UPGRADE = "!upgrade-files v0.3.1"
FINAL = re.compile(r"v\d+\.\d+\.\d+", re.ASCII)


def context(roster=None):
    return Context(GLOBAL, "Workshop admin", FINAL, roster)


# ----------------------------------------------------------------------------- the grammar


def test_the_command_parses_on_the_servers_bot_alone():
    found = parse(UPGRADE, context())
    assert isinstance(found, Command) and (found.verb, found.version) == ("upgrade-files", "v0.3.1")
    assert parse(found.text(), context()) == found
    there = parse(UPGRADE, context(Roster(("alice",))))
    assert isinstance(there, Rejected) and "is the server's" in there.reason


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("!upgrade-files", "VERSION"),
        ("!upgrade-files v0.3.1rc1", "expected a release tag this server takes"),
        ("!upgrade-files main", "expected a release tag this server takes"),
        (f"{UPGRADE} now", "is not an argument of !upgrade-files"),
    ],
)
def test_a_malformed_command_is_refused(text, why):
    found = parse(text, context())
    assert isinstance(found, Rejected) and why in found.reason, found


# ------------------------------------------------------------------------------ admin.toml


@pytest.fixture
def site(tmp_path):
    made = make_site(tmp_path)
    text = made.config_path.read_text()
    made.config_path.write_text(text.replace("[global]\n", f"{EXTRA}\n[global]\n", 1))
    return made


def config(site, extra=None):
    text = site.config_path.read_text()
    if extra is not None:
        text = text.replace(EXTRA, extra)
    return parse_admin_config(text, roots=site.roots)


@pytest.mark.parametrize(
    "value",
    ["https://files.example.org/", "https://files.example.org/x", "ftp://files.example.org",
     "https://user:s3cret@files.example.org", "https://FILES.example.org", "https://.",
     "https://-x.example.org", "https://a..b", "https://x-.example.org",
     "https://files.example.org:65536", "https://files.example.org:0", "https://x."],
)  # fmt: skip
def test_files_host_url_is_a_bare_https_address_never_quoted(site, value):
    """#1126's review, 2 and 3: label by label, a port up to 65535; the refusal never shows
    the value, which could hold a user or a token (as release_repo's, #959)."""
    with pytest.raises(AdminConfigError, match="files_host_url") as refused:
        config(site, f'console_url = "https://admin.example.org"\nfiles_host_url = "{value}"\n')
    assert value not in str(refused.value) and "s3cret" not in str(refused.value)


@pytest.mark.parametrize(
    "value", ["https://files.example.org:65535", "https://a-b.c1.example.org", "https://x:8443"]
)
def test_files_host_url_takes_a_host_and_a_port(site, value):
    extra = f'console_url = "https://admin.example.org"\nfiles_host_url = "{value}"\n'
    assert config(site, extra).files_host_url == value


def test_a_refused_console_url_is_never_quoted(site):
    with pytest.raises(AdminConfigError, match="console_url") as refused:
        config(site, 'console_url = "https://user:s3cret@admin.example.org"\n')
    assert "s3cret" not in str(refused.value)


def test_http_is_for_an_rc_server_alone(site):
    """The rig's test files host has no DNS name (#993's design §7): http, on an rc server."""
    http = 'console_url = "https://admin.example.org"\nfiles_host_url = "http://10.0.0.5"\n'
    with pytest.raises(AdminConfigError, match="https on a final server") as refused:
        config(site, http)
    assert "10.0.0.5" not in str(refused.value)  # never the value (#1126's re-review, a)
    text = site.config_path.read_text().replace(EXTRA, http)
    text = re.sub(r'^release = "final"$', 'release = "rc"', text, count=1, flags=re.M)
    if 'release = "rc"' not in text:
        text = text.replace("[global]\n", 'release = "rc"\n[global]\n', 1)
    assert parse_admin_config(text, roots=site.roots).files_host_url == "http://10.0.0.5"
    assert config(site, "").files_host_url == ""  # optional


# ------------------------------------------------------------------------------ the action


def build(site, extra=None, cmd=None):
    cmd = cmd or Command("upgrade-files", version="v0.3.1")
    layout = site.paths.layout
    return upgradefiles.build(cmd, config(site, extra), plan="P-9", bot=GLOBAL, layout=layout)


def test_the_action_runs_the_script_with_the_commands_and_admin_tomls_values(site):
    action = build(site)
    layout = site.paths.layout
    script = f"{layout.release}/workshop/{upgradefiles.SCRIPT}"
    want = (layout.python, "-E", "-s", "-B", "-u", script, "--plan", "P-9", "--release",
            "v0.3.1", "--files-url", URL, "--opt", posixpath.dirname(layout.release),
            "--requests", layout.files_request)  # fmt: skip
    (step,) = action.steps
    assert step.argv == want and step.dry_run == (*want, "--dry-run")
    assert (action.verb, action.workshop, action.bot, action.hashed) == (
        "upgrade-files", "", GLOBAL, DRY_RUN)  # fmt: skip
    assert action.targets == ("v0.3.1",) and action.timeout == 1800
    assert Layout().files_request == "/var/lib/zab-files-request"  # tmpfiles.conf's


@pytest.mark.parametrize(
    ("extra", "why"),
    [
        ('console_url = "https://admin.example.org"\n', "admin.toml has no files_host_url"),
        (f'files_host_url = "{URL}"\n', "admin.toml has no console_url, so no Caddy serves"),
    ],
)
def test_without_its_settings_it_is_refused_before_any_script(site, extra, why):
    with pytest.raises(ActionError, match=why):
        build(site, extra)


# -------------------------------------------------------------------------- plan and apply


@pytest.fixture
async def server(site):
    runner = DoneRunner()
    srv = site.server(planner=planning.Planning(runner, restart=lambda: None))
    srv.runner = runner
    await srv.start()
    yield srv
    await srv.close()


async def say(server, sender, text, mid):
    await bot_of(server, GLOBAL).on_message(incoming(sender, text, stream=ADMINS_CH, mid=mid))
    await settle(server)


@pytest.mark.parametrize("sender", [DEE, ALICE])  # a deployer; a global admin, no deployer
async def test_a_deployer_or_a_global_admin_requests_it_and_one_deployer_approves(
    site, server, sender
):
    """The design's §5: the deploy class, one deployer, no phrase; a server plan, which holds
    every workshop while it applies."""
    plan = await request(server, UPGRADE, sender=sender, bot=GLOBAL, stream=ADMINS_CH, mid=5000)
    assert plan.state == PENDING and (plan.workshop, plan.bot) == ("", GLOBAL)
    needs = plan.requirement
    assert (needs.klass, needs.needed, needs.phrase) == ("deploy", 1, ())
    text = posts(site, GLOBAL)[-2]["content"]
    assert f"`{UPGRADE}`" in text and "**Targets** (1): v0.3.1" in text
    assert "checks the release's signature against its own `allowed_signers`" in text
    await say(server, ALICE, f"!approve {plan.name} {plan.hash[:6]}", LATE)
    assert server.store.get(plan.id).state == PENDING and not server.runner.applied
    await say(server, DEE, f"!approve {plan.name} {plan.hash[:6]}", LATE + 1)
    (job,) = server.runner.applied
    assert job.fleet is None and job.action.verb == "upgrade-files"
    assert server.store.get(plan.id).state == DONE


async def test_an_organizer_is_refused(site, server):
    await say(server, OLGA, UPGRADE, 5000)
    assert "nothing was done" in posts(site, GLOBAL)[-1]["content"]
    assert server.store.db.execute("SELECT COUNT(*) FROM plans").fetchone() == (0,)


async def test_the_workshops_bot_and_its_help_send_it_to_the_servers(site, server):
    await bot_of(server, HARVARD).on_message(incoming(DREW, UPGRADE, mid=5000))
    assert "server's: send it to the server's bot" in posts(site, HARVARD)[-1]["content"]
    await say(server, DEE, "!help upgrade-files", 5001)
    assert "!upgrade-files VERSION" in posts(site, GLOBAL)[-1]["content"]


async def test_a_host_running_that_code_gets_no_plan_through_the_bot(tmp_path, monkeypatch):
    """#1126's review, 7: the script's dry run exiting 3 (`NOTHING`) answers `☑`, no plan."""
    from . import test_admin_runner as rt

    made = rt.site.__wrapped__(tmp_path, monkeypatch)
    text = made.config_path.read_text()
    made.config_path.write_text(text.replace("[global]\n", f"{EXTRA}\n[global]\n", 1))
    rt.fake(made, upgradefiles.SCRIPT, 'print("the files host runs that files_tree already")\n'
            "sys.exit(3)\n")  # fmt: skip
    srv = await rt.start(made)
    try:
        plan = await rt.request(srv, UPGRADE, sender=DEE, bot=GLOBAL, stream=ADMINS_CH)
    finally:
        await srv.close()
    assert plan.state == "unchanged"
    assert posts(made, GLOBAL)[-1]["content"].startswith(f"☑ **{plan.name}** · `{UPGRADE}`")


def test_a_refused_refserve_url_is_never_quoted(site):
    """#1126's re-review, b: a workshop's refserve_url could hold a user or a token too."""
    text = site.config_path.read_text().replace(
        'refserve_url = "https://files.mathagents.org"',
        'refserve_url = "https://user:s3cret@files.mathagents.org"', 1)  # fmt: skip
    with pytest.raises(AdminConfigError, match="refserve_url") as refused:
        parse_admin_config(text, roots=site.roots)
    assert "s3cret" not in str(refused.value)


def test_a_missing_refserve_url_is_required(site):
    """#1129's review, n3: read `unquoted`, a missing refserve_url is still `is required`."""
    text = site.config_path.read_text().replace(
        'refserve_url = "https://files.mathagents.org"\n', "", 1)  # fmt: skip
    with pytest.raises(AdminConfigError, match="refserve_url is required"):
        parse_admin_config(text, roots=site.roots)
