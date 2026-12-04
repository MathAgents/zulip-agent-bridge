"""`!set-server` on the `[global]` bot (docs/ADMIN.md §2.11; #1142): the grammar, the action
built from admin.toml, the plan in the deploy class, the restart after it, and the root helper's
change of a key of admin.toml's own (`confighelper.Change` with no workshop). The script itself,
`workshop/admin/set_server.py`, has its own tests (`tests/workshop/test_set_server.py`)."""

import dataclasses
import json
import re
import tomllib
from pathlib import Path

import pytest

from zab.admin import config, confighelper, grammar, setserver
from zab.admin.actions import DRY_RUN, ActionError
from zab.admin.config import parse_admin_config
from zab.admin.grammar import Command, Context, Rejected, Roster, parse
from zab.admin.planning import Planning
from zab.admin.plans import DONE, PENDING

from .botkit import ADMINS_CH, ALICE, DEE, DREW, GLOBAL, HARVARD, OLGA, incoming, make_site
from .test_admin_confighelper import Helper, refused
from .test_admin_newworkshop import DoneRunner, flags
from .test_admin_planning import LATE, bot_of, posts, request, settle

URL = "https://files.example.org"
HTTP = "http://files.example.org:8080"  # an rc server's alone
CONSOLE = 'console_url = "https://admin.example.org"\n'
GLOBAL_CTX = Context(GLOBAL, "Workshop admin", re.compile(r"^v\d+\.\d+\.\d+$"), None)
CREDENTIAL = "https://user:s3cret@files.example.org"


# ------------------------------------------------------------------------------ the grammar


@pytest.mark.parametrize(
    ("line", "value"),
    [
        (f"!set-server files_host_url={URL}", URL),
        ("!set-server files_host_url=https://files.example.org:8443", f"{URL}:8443"),
        # http: the grammar takes its shape; the plan refuses it on a final server
        (f"!set-server files_host_url={HTTP}", HTTP),
        ("!set-server files_host_url=none", ""),
    ],
)
def test_set_server_parses_and_reads_its_own_text_back(line, value):
    found = parse(line, GLOBAL_CTX)
    assert isinstance(found, Command) and found.files_host_url == value
    assert found.text() == line and parse(found.text(), GLOBAL_CTX) == found  # the rebuild's


@pytest.mark.parametrize(
    ("line", "why"),
    [
        ("!set-server", "each setting is required"),
        # criterion 2: every other key refused by its name, never with its value
        ("!set-server console_url=https://x.example.org", "`console_url` is not a key"),
        ("!set-server release_repo=https://github.com/a/b.git", "`release_repo` is not a key"),
        ("!set-server admins=101", "`admins` is not a key `!set-server` sets"),
        (f"!set-server files_host_url={URL} release=rc", "`release` is not a key"),
        ("!set-server a.b=1", "that key is not a key `!set-server` sets"),
        ("!set-server foo=bar", "that key is not a key `!set-server` sets"),
        # Codex on #1151: a credential's base64 padding looks like `key=`: never named, and a
        # malformed setting before it is refused first, by the value's rule
        ("!set-server ZHVtbXk=", "that key is not a key `!set-server` sets"),
        ("!set-server files_host_url= ZHVtbXk=", "`files_host_url=` takes"),
        (f"!set-server files_host_url={URL} abc123def==", "that key is not a key"),
        # criterion 3: the loader's shape, the value never echoed (#1129)
        (f"!set-server files_host_url={CREDENTIAL}", "`files_host_url=` takes https://HOST or"),
        (f"!set-server files_host_url={URL}/x", "`files_host_url=` takes"),
        (f"!set-server files_host_url={URL}/", "`files_host_url=` takes"),
        ("!set-server files_host_url=https://FILES.example.org", "`files_host_url=` takes"),
        ("!set-server files_host_url=", "`files_host_url=` takes"),
        (f"!set-server files_host_url={URL} files_host_url=none", "is given twice"),
        (f"!set-server {URL}", "`!set-server` takes `key=value` words alone"),
        # Codex on #1151: a stray word, never quoted, whatever its characters (#1158: the rest)
        ("!set-server ZHVtbXkx", "`!set-server` takes `key=value` words alone: !set-server"),
        (f"!set-server files_host_url={URL} ZHVtbXkx", "`!set-server` takes `key=value` words"),
    ],
)
def test_set_server_refuses_at_once_naming_the_key_alone(line, why):
    found = parse(line, GLOBAL_CTX)
    assert isinstance(found, Rejected) and why in found.reason, found
    values = [word.partition("=")[2] or word for word in line.split(" ")[1:]]
    assert not [v for v in values if "://" in v and v in found.reason], found.reason
    assert "ZHVtbXk" not in found.reason and "abc123def" not in found.reason, found.reason
    assert "ZHVtbXkx" not in found.reason and "files.example.org" not in found.reason, found.reason


@pytest.mark.parametrize(
    "line",
    [
        f'!set-server "files_host_url"={URL}',
        f"!set-server 'files_host_url'={URL}",
        f"!set-server f\u0456les_host_url={URL}",  # a Cyrillic i
        f"!set-server files_host_url ={URL}",
        f"!set-server files_host_url= {URL}",
    ],
)
def test_a_key_in_another_form_is_that_key_never_its_value(line):
    """The review of #1151, N4: a quoted key, a look-alike, or a space around `=` is no key the
    verb sets; the refusal names none, and shows no value."""
    found = parse(line, GLOBAL_CTX)
    assert isinstance(found, Rejected), found
    assert URL not in found.reason and "files.example.org" not in found.reason, found.reason
    assert found.reason.startswith(
        ("that key is not a key", "`files_host_url=` takes", "`!set-server` takes `key=value`")
    ), found


def test_the_keys_it_names_are_the_loaders(tmp_path):
    """`grammar.ADMIN_TOML_KEYS`, the words a refusal may name, are the keys the loader reads at
    admin.toml's top level, no more (a test of the loader's own `_Table.used`)."""
    made = make_site(tmp_path)
    top = config._Table(tomllib.loads(made.config_path.read_text()))
    config._config(top, made.roots)
    assert top.used == grammar.ADMIN_TOML_KEYS


def test_set_server_is_the_servers_bots():
    ws = Context(HARVARD, "Workshop admin · harvard-2026", GLOBAL_CTX.release_pattern,
                 Roster(("alice",)))  # fmt: skip
    found = parse(f"!set-server files_host_url={URL}", ws)
    assert isinstance(found, Rejected) and "the server's: send it to the server's bot" in (
        found.reason
    )


# ------------------------------------------------------------------------------- the action


@pytest.fixture
def site(tmp_path):
    made = make_site(tmp_path)
    text = made.config_path.read_text()
    made.config_path.write_text(text.replace("[global]\n", f"{CONSOLE}\n[global]\n", 1))
    return made


def config_of(site, **changes):
    config = parse_admin_config(site.config_path.read_text(), roots=site.roots)
    return dataclasses.replace(config, **changes)


def build(site, value, config=None):
    cmd = Command("set-server", files_host_url=value)
    return setserver.build(
        cmd, config or config_of(site), plan="P-9", bot=GLOBAL, layout=site.paths.layout,
        config_path=str(site.config_path),
    )  # fmt: skip


def test_the_action_names_the_key_its_old_value_and_its_new_one(site):
    action = build(site, URL)
    assert (action.verb, action.workshop, action.bot) == ("set-server", "", GLOBAL)
    assert action.hashed == DRY_RUN and action.targets == ("files_host_url",)
    assert action.inputs == (str(site.config_path),)  # admin.toml changed in between: STALE
    (step,) = action.steps
    assert step.dry_run == (*step.argv, "--dry-run")
    assert step.argv[step.argv.index("-u") + 1].endswith("/workshop/admin/set_server.py")
    assert flags(step.argv) == [
        ("--plan", "P-9"), ("--key", "files_host_url"), ("--value", URL),
        ("--request-dir", "/var/lib/zab-admin-config/requests"),
        ("--result", "/var/lib/zab-admin-config/result.json"),
    ]  # fmt: skip
    assert action.args == (f"files_host_url={URL}",)
    assert "admin.toml's **files_host_url**, through the config helper" in action.notes[0]
    held = config_of(site, files_host_url=URL)
    argv = build(site, f"{URL}:8443", held).steps[0].argv
    assert ("--was", URL) in flags(argv) and ("--value", f"{URL}:8443") in flags(argv)
    removed = build(site, "", held).steps[0].argv
    assert removed[-1] == "--remove" and ("--was", URL) in flags(removed)
    assert "--value" not in removed and build(site, "", held).args == ("files_host_url=none",)


@pytest.mark.parametrize(
    ("value", "changes", "why"),
    [
        (URL, {"files_host_url": URL}, "files_host_url is that address already"),
        ("", {}, "admin.toml has no files_host_url: nothing to remove"),
        (URL, {"console_url": ""}, "admin.toml has no console_url, so no Caddy would serve"),
        (None, {}, "not a whole !set-server command"),
    ],
)
def test_a_change_that_changes_nothing_or_cant_serve_is_refused_before_any_script(
    site, value, changes, why
):
    with pytest.raises(ActionError, match=re.escape(why)):
        build(site, value, config_of(site, **changes))


def test_an_empty_key_is_removed_or_set_as_the_file_holds_it(site):
    """Codex round 1: `files_host_url = ""` loads as none, but a release before 0.2.24 refuses
    the key, so `none` removes it; the plan says the file holds it empty (`--was-empty`)."""
    text = site.config_path.read_text().replace(CONSOLE, f'{CONSOLE}files_host_url = ""\n', 1)
    site.config_path.write_text(text)
    assert config_of(site).files_host_url == ""
    removed = build(site, "").steps[0].argv
    assert removed[-2:] == ("--was-empty", "--remove") and "--was" not in removed
    argv = build(site, URL).steps[0].argv
    assert argv[-1] == "--was-empty" and ("--value", URL) in flags(argv[:-1])


def test_http_is_for_an_rc_server_alone_and_never_quoted(site):
    """Criterion 3: the loader's own check (`config._files_host_url`), with the server's
    `release`, at the request; the refusal never shows the value (#1129)."""
    with pytest.raises(ActionError, match="https on a final server") as refusal:
        build(site, HTTP)
    assert HTTP not in str(refusal.value)
    rc = config_of(site, release="rc")
    assert ("--value", HTTP) in flags(build(site, HTTP, rc).steps[0].argv)


# --------------------------------------------------------------------------------- the plan


@pytest.fixture
async def server(site):
    runner, restarts = DoneRunner(), []
    srv = site.server(planner=Planning(runner, restart=lambda: restarts.append(1)))
    srv.runner, srv.restarts = runner, restarts
    await srv.start()
    yield srv
    await srv.close()


SET = f"!set-server files_host_url={URL}"


async def say(server, sender, text, mid):
    await bot_of(server, GLOBAL).on_message(incoming(sender, text, stream=ADMINS_CH, mid=mid))
    await settle(server)


@pytest.mark.parametrize("sender", [DEE, ALICE])  # a deployer; a global admin, no deployer
async def test_one_deployers_approval_then_the_bots_restart(site, server, sender):
    """Criteria 1 and 4: a server plan in the deploy class, requested by a deployer or a global
    admin, approved by one deployer, no phrase; its apply holds every workshop's lock, and the
    bots restart after it, which loads the file."""
    plan = await request(server, SET, sender=sender, bot=GLOBAL, stream=ADMINS_CH)
    assert plan.state == PENDING and (plan.workshop, plan.bot) == ("", GLOBAL)
    needs = plan.requirement
    assert (needs.klass, needs.needed, needs.phrase) == ("deploy", 1, ())
    text = posts(site, GLOBAL)[-2]["content"]
    assert text.startswith(f"**{plan.name}** · server · `{SET}`")
    assert "A change of admin.toml's **files_host_url**" in text
    await say(server, ALICE, f"!approve {plan.name} {plan.hash[:6]}", LATE)  # no deployer
    assert server.store.get(plan.id).state == PENDING and not server.runner.applied
    await say(server, DEE, f"!approve {plan.name} {plan.hash[:6]}", LATE + 1)
    assert server.store.get(plan.id).state == DONE and server.restarts == [1]
    (job,) = server.runner.applied
    assert job.fleet is None and job.action.verb == "set-server"
    assert server.planner.busy("harvard-2026") == plan.id  # until the restart
    assert server.planner.busy("zab-test") == plan.id


async def test_a_refused_change_is_said_with_no_plan_to_approve(site, server):
    plan = await request(server, "!set-server files_host_url=none", sender=DREW, bot=GLOBAL,
                         stream=ADMINS_CH)  # fmt: skip
    assert plan.state == "refused" and "nothing to remove" in plan.note
    assert server.runner.prepared == []


async def test_an_organizer_is_refused(site, server):
    await say(server, OLGA, SET, 5000)
    assert "nothing was done" in posts(site, GLOBAL)[-1]["content"]
    assert server.store.db.execute("SELECT COUNT(*) FROM plans").fetchone() == (0,)


# --------------------------------------------------------------------------- the root helper


@pytest.fixture
def helper(tmp_path):
    return Helper(tmp_path)


def change(helper, values, was, plan="P-44"):
    body = {"version": 1, "plan": plan, "set": values, "was": was}
    (Path(helper.paths.requests) / "request.json").write_text(json.dumps(body))


def test_the_helper_adds_replaces_and_removes_the_line_alone(helper):
    """Criterion 4: added after the last key before the first table, every other line kept;
    replaced in place, its comment kept; removed, which gives the file back as it was. Each
    keeps the file before as admin.toml.bak; the record names the key old and new."""
    config = helper.site.config_path
    first = config.read_text()
    others = {k: v for k, v in helper.files().items() if k != "admin.toml"}
    change(helper, {"files_host_url": URL}, {"files_host_url": None})
    assert helper.run() == 0
    text = config.read_text()
    added = f'plan_ttl_minutes = 10\nfiles_host_url = "{URL}"\n'
    assert text == first.replace("plan_ttl_minutes = 10\n", added, 1)
    assert (helper.etc / "admin.toml.bak").read_text() == first
    assert {
        k: v for k, v in helper.files().items() if k not in ("admin.toml", "admin.toml.bak")
    } == (others)
    loaded = parse_admin_config(text, roots=helper.site.roots)
    assert loaded.files_host_url == URL
    assert loaded.workshops == parse_admin_config(first, roots=helper.site.roots).workshops
    result = helper.result()
    assert result["ok"] is True and result["workshop"] is None
    assert result["message"] == "admin.toml's files_host_url changed; admin.toml.bak kept"
    (line,) = (Path(helper.paths.state) / "changes.jsonl").read_text().splitlines()
    record = json.loads(line)
    assert (record["event"], record["plan"]) == ("set-server", "P-44") and "workshop" not in record
    assert record["changes"] == {"files_host_url": {"old": None, "new": URL}}
    # replaced, its comment kept
    config.write_text(text.replace(f'"{URL}"', f'"{URL}"  # the files host', 1))
    change(helper, {"files_host_url": f"{URL}:8443"}, {"files_host_url": URL}, plan="P-45")
    assert helper.run() == 0
    assert f'files_host_url = "{URL}:8443"  # the files host\n' in config.read_text()
    # removed
    config.write_text(text)
    change(helper, {"files_host_url": None}, {"files_host_url": URL}, plan="P-46")
    assert helper.run() == 0
    assert config.read_text() == first


@pytest.mark.parametrize(
    ("values", "was", "reason"),
    [
        ({"files_host_url": URL}, {"files_host_url": "https://x.org"}, "changed since the plan"),
        ({"files_host_url": None}, {"files_host_url": None}, "files_host_url is unchanged"),
        ({"console_url": URL}, {"console_url": None}, "a change sets files_host_url alone"),
        ({"ami": URL}, {"ami": None}, "a change sets files_host_url alone"),
        ({"files_host_url": f"{URL}/x"}, {"files_host_url": None}, "the new admin.toml is refused"),
        ({"files_host_url": HTTP}, {"files_host_url": None}, "https on a final"),
        ({"files_host_url": 5}, {"files_host_url": None}, "files_host_url is not text"),
    ],
)
def test_a_refused_change_changes_no_file_and_never_shows_the_value(helper, values, was, reason):
    """Criterion 3 again, at the apply: the strict loader on the whole new file."""
    change(helper, values, was)
    refused(helper, reason)
    said = helper.result()["message"]
    assert HTTP not in said and f"{URL}/x" not in said


def test_an_empty_key_is_the_files_own_value(helper):
    """Codex round 1: the helper reads `files_host_url = ""` as "", as the file holds it, so
    a removal takes the line, a new value rewrites it, and a plan that read none is refused."""
    config = helper.site.config_path
    first = config.read_text()
    empty = first.replace("[global]\n", 'files_host_url = ""\n[global]\n', 1)
    config.write_text(empty)
    change(helper, {"files_host_url": URL}, {"files_host_url": None})
    refused(helper, "admin.toml's files_host_url changed since the plan")
    change(helper, {"files_host_url": URL}, {"files_host_url": ""}, plan="P-45")
    assert helper.run() == 0
    assert config.read_text() == empty.replace('""', f'"{URL}"')
    config.write_text(empty)
    change(helper, {"files_host_url": None}, {"files_host_url": ""}, plan="P-46")
    assert helper.run() == 0
    assert config.read_text() == first


@pytest.mark.parametrize("quoted", ['"files_host_url"', "'files_host_url'"])
@pytest.mark.parametrize("value", [URL + ":8443", None])
def test_a_quoted_key_is_edited_by_hand(helper, value, quoted):
    """The review of #1151, N3 and N2: a quoted `"files_host_url"`, or a literal-quoted one, is
    the key's line, which the helper refuses for a deployer to edit by hand, never a second
    line beside it."""
    config = helper.site.config_path
    config.write_text(
        config.read_text().replace("[global]\n", f'{quoted} = "{URL}"\n[global]\n', 1)
    )
    change(helper, {"files_host_url": value}, {"files_host_url": URL})
    refused(helper, "before admin.toml's first table: edit it by hand")


@pytest.mark.parametrize(
    "header", ['["global"]', "['global']", '[ "global" ]  # its scope', '["\\u0067lobal"]']
)
def test_a_quoted_first_header_still_ends_the_top_level_keys(helper, header):
    """Codex on #1151: `["global"]`, which the loader takes, is a table too: the line goes
    before it, never into `[global]`, and removing it gives the file back."""
    config = helper.site.config_path
    first = config.read_text().replace("[global]\n", f"{header}\n", 1)
    config.write_text(first)
    change(helper, {"files_host_url": URL}, {"files_host_url": None})
    assert helper.run() == 0, helper.result()["message"]
    assert f'plan_ttl_minutes = 10\nfiles_host_url = "{URL}"\n\n{header}\n' in config.read_text()
    change(helper, {"files_host_url": None}, {"files_host_url": URL}, plan="P-45")
    assert helper.run() == 0 and config.read_text() == first


def test_a_hand_formed_line_and_a_wider_change_are_refused(helper, monkeypatch):
    config = helper.site.config_path
    config.write_text(
        config.read_text().replace("[global]\n", f"files_host_url = '{URL}'\n[global]\n", 1)
    )
    change(helper, {"files_host_url": None}, {"files_host_url": URL})
    refused(
        helper, 'files_host_url is not a line `files_host_url = "…"` before admin.toml\'s first'
    )
    real = confighelper._rewrite
    monkeypatch.setattr(confighelper, "_rewrite", lambda *a: real(*a).replace("= 10", "= 11", 1))
    config.write_text(helper.files()["admin.toml"][1].decode().replace(f"'{URL}'", f'"{URL}"'))
    change(helper, {"files_host_url": None}, {"files_host_url": URL})
    refused(helper, "the new admin.toml would change more than these keys")
    assert tomllib.loads(config.read_text())["files_host_url"] == URL
