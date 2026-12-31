"""`workshop/admin/set_server.py` (docs/ADMIN.md §2.11; #1142): the plan's dry run and the apply
of `!set-server`, through the real root helper (`zab.admin.confighelper`), as
`test_set_workshop.py` drives `!set-workshop`'s."""

from __future__ import annotations

import new_workshop as nw
import pytest
import set_server as ss

from zab.admin.config import FILES_HOST_URL, parse_admin_config

from .test_new_workshop import server  # noqa: F401 - the fixture

URL = "https://files.example.org"


def argv(s, *more):
    tmp = s["tmp"]
    return [
        "--plan", "P-9", "--key", "files_host_url",
        "--request-dir", str(tmp / "requests"), "--result", str(tmp / "helper-state/result.json"),
        *more,
    ]  # fmt: skip


def loaded(s):
    return parse_admin_config(s["config"].read_text(), roots=s["roots"])


def test_the_dry_run_shows_the_line_old_and_new_and_changes_nothing(server, capsys):  # noqa: F811
    before = server["config"].read_text()
    assert ss.main(argv(server, "--value", URL, "--dry-run")) == 0
    out = capsys.readouterr().out
    assert out.startswith("A change of admin.toml's own keys, before its first table:\n\n")
    assert f'- files_host_url: none\n+ files_host_url = "{URL}"\n  affects: !upgrade-files' in out
    assert "'files host: no answer', or 'no update status' with its free space" in out
    assert "the bots restart" in out
    assert ss.main(argv(server, "--was", URL, "--remove", "--dry-run")) == 0
    out = capsys.readouterr().out
    assert f'- files_host_url = "{URL}"\n+ files_host_url: none\n' in out
    assert "!upgrade-files is refused" in out and "before 0.2.24 needs it removed first" in out
    assert server["config"].read_text() == before
    assert list((server["tmp"] / "requests").iterdir()) == []


def test_the_apply_sets_then_removes_the_key_through_the_helper(server, capsys):  # noqa: F811
    before = server["config"].read_text()
    assert ss.main(argv(server, "--value", URL)) == 0
    out = capsys.readouterr().out
    assert "the config helper: admin.toml's files_host_url changed; admin.toml.bak kept" in out
    assert loaded(server).files_host_url == URL
    assert not (server["tmp"] / "requests" / "request.json").exists()
    assert ss.main(argv(server, "--was", URL, "--remove")) == 0
    assert loaded(server).files_host_url == "" and server["config"].read_text() == before


def test_a_file_changed_since_the_plan_is_refused_by_the_helper(server, capsys):  # noqa: F811
    before = server["config"].read_text()
    assert ss.main(argv(server, "--was", "https://x.example.org", "--value", URL)) == 1
    assert "admin.toml's files_host_url changed since the plan" in capsys.readouterr().out
    assert server["config"].read_text() == before


def test_an_empty_key_is_shown_and_removed(server, capsys):  # noqa: F811
    """Codex round 1: `--was-empty`, what the plan read of `files_host_url = ""`."""
    before = server["config"].read_text()
    server["config"].write_text(before.replace("[global]\n", 'files_host_url = ""\n[global]\n'))
    assert ss.main(argv(server, "--was-empty", "--remove", "--dry-run")) == 0
    assert '- files_host_url = ""\n+ files_host_url: none\n' in capsys.readouterr().out
    assert ss.main(argv(server, "--was-empty", "--remove")) == 0
    assert server["config"].read_text() == before


def test_a_silent_helper_has_the_change_withdrawn(server, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(nw, "WAIT", 0.01)
    monkeypatch.setattr(nw.time, "sleep", lambda seconds: None)
    assert ss.main(argv(server, "--value", URL)) == 1
    assert "the request is withdrawn, and nothing was changed" in capsys.readouterr().out
    assert list((server["tmp"] / "requests").iterdir()) == []


@pytest.mark.parametrize(
    "more",
    [
        ("--value", f"{URL}/x"),
        ("--value", "https://user:s3cret@files.example.org"),
        ("--was", URL, "--value", URL),  # what it holds already
        ("--remove",),  # it has none
        ("--value", ""),
        ("--value", "https://files.example.org:65536"),  # Codex round 3: the loader's rule
        ("--value", "https://files..example.org"),
    ],
)
def test_arguments_outside_the_rules_are_refused(server, capsys, more):  # noqa: F811
    assert ss.main(argv(server, *more, "--dry-run")) == 2
    err = capsys.readouterr().err
    assert err.startswith("set_server.py: ") and "s3cret" not in err


@pytest.mark.parametrize(
    "words",
    [
        ("--value", URL, "--remove"),
        (),
        ("--key", "console_url", "--value", URL),
        ("--was", URL, "--was-empty", "--remove"),
    ],
)
def test_one_new_value_of_a_known_key_alone(server, words):  # noqa: F811
    with pytest.raises(SystemExit):
        ss.main(argv(server, *words))


def test_the_address_rule_is_the_loaders():
    """The script's copy of `config.FILES_HOST_URL` (it imports no `zab`), kept equal."""
    assert ss._URL.pattern == FILES_HOST_URL.pattern and ss._URL.flags == FILES_HOST_URL.flags
