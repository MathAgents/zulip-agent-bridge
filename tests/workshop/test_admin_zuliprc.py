"""A malformed zuliprc is named, never quoted (#523).

configparser's errors quote the offending line, which may be `key=…`. `admin_common.load_zuliprc`
says only the file and what failed, and each admin script that loads a zuliprc says that and no
more: in its stdout, its stderr and any traceback. The scripts run as the admin bot runs them, as
subprocesses whose output is captured (`zab.admin.runner`), on decoy files in a tmp dir: never a
real key (CONTRIBUTING.md, rule 2).
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import subprocess
import sys
import traceback

import admin_common as ac
import httpx
import move_bots
import push_waker
import pytest
import zulip_provision as zp

from .scope import scoped

ADMIN = pathlib.Path(__file__).resolve().parents[2] / "workshop" / "admin"
DECOY = "DECOY-SECRET-523"  # a decoy, never a real key
SITE = "https://zulip.example.org"
GOOD = f"[api]\nemail=p@example.org\nkey={'K' * 32}\nsite={SITE}\n"
#: A zuliprc with the decoy on the line configparser can't read, and the type of its error.
MALFORMED = {
    "before [api]": (f"key={DECOY}\n[api]\nemail=p@example.org\nsite={SITE}\n".encode(),
                     "MissingSectionHeaderError"),
    "no =": (f"[api]\nemail=p@example.org\nsite={SITE}\nkey {DECOY}\n".encode(), "ParsingError"),
    "no name": (f"[api]\nemail=p@example.org\nsite={SITE}\n=key={DECOY}\n".encode(),
                "ParsingError"),
    "not UTF-8": (f"[api]\nemail=p@example.org\nsite={SITE}\nkey={DECOY}".encode() + b"\xff\n",
                  "UnicodeDecodeError"),
}  # fmt: skip
ROSTER = "slug,first_name,last_name,email\ncarol,Carol,Example,carol@example.org\n"
_HEAD = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
KEY = "ssh-ed25519 " + base64.b64encode(_HEAD + bytes(range(32))).decode()  # test_new_workshop's


@pytest.fixture(params=sorted(MALFORMED))
def bad(request, tmp_path) -> tuple[pathlib.Path, str]:
    """A malformed decoy zuliprc in a tmp dir, and the error's type."""
    data, why = MALFORMED[request.param]
    path = tmp_path / "decoy.zuliprc"
    path.write_bytes(data)
    path.chmod(0o600)
    return path, why


def shown(exc: BaseException) -> str:
    """Everything a traceback of `exc` prints, its chain included."""
    return "".join(traceback.format_exception(exc))


# ------------------------------------------------------------------------------- load_zuliprc


def test_a_malformed_zuliprc_is_named_by_its_type_and_chains_nothing(bad):
    path, why = bad
    with pytest.raises(ValueError) as caught:
        ac.load_zuliprc(str(path))
    exc = caught.value
    assert str(exc) == f"{path}: {why}"
    assert exc.__cause__ is None and exc.__context__ is None and exc.__suppress_context__
    assert DECOY not in shown(exc)


@pytest.mark.parametrize(
    ("text", "said"),
    [
        (f"[apl]\nkey={DECOY}\n", "no [api] section"),
        (f"[api]\nemail=p@example.org\nsite={SITE}\n[other]\nkey={DECOY}\n", "no key in [api]"),
        (f"[api]\nkey={DECOY}\nsite={SITE}\n", "no email in [api]"),
        (f"[api]\nkey={DECOY}\nemail=p@example.org\n", "no site in [api]"),
        (f"[api]\nkey={DECOY}\nemail=p@example.org\nsite=http://zulip.example.org\n",
         "the Zulip site must use HTTPS"),
    ],
)  # fmt: skip
def test_a_zuliprc_without_a_part_says_which(tmp_path, text, said):
    path = tmp_path / "decoy.zuliprc"
    path.write_text(text)
    with pytest.raises(ValueError) as caught:
        ac.load_zuliprc(str(path))
    assert str(caught.value) == f"{path}: {said}"
    assert DECOY not in shown(caught.value)


def test_a_good_zuliprc_and_a_missing_one(tmp_path):
    path = tmp_path / "p.zuliprc"
    path.write_text(GOOD.replace(SITE, SITE + "/"))
    assert ac.load_zuliprc(str(path)) == (SITE, "p@example.org", "K" * 32)
    with pytest.raises(FileNotFoundError):  # its message is the path's alone
        ac.load_zuliprc(str(tmp_path / "missing.zuliprc"))


def sent_to(site: str) -> str:
    """Where the scripts' client sends its first request for a zuliprc's `site`."""
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"result": "success"})

    zp.ZulipAdmin(site, "p@example.org", "K", transport=httpx.MockTransport(answer)).me()
    return asked[0]


#: Every form of site that a zuliprc in use has or may have, and where its requests go.
SITES = {
    "https://org.zulipchat.com": "https://org.zulipchat.com",  # as Zulip's own download has it
    "https://zulip.example.org/": "https://zulip.example.org",
    "https://zulip.example.org//": "https://zulip.example.org",
    "https://zulip.example.org:8443": "https://zulip.example.org:8443",
    "https://zulip.example.org:443/": "https://zulip.example.org",
    "https://zulip.example.org:": "https://zulip.example.org",
    "https://zulip.example.org:0": "https://zulip.example.org:0",  # httpx connects to 443
    "https://Zulip.Example.org": "https://zulip.example.org",
    "https://zulip.example.org/chat/": "https://zulip.example.org/chat",
    "https://zulip_test.example.org": "https://zulip_test.example.org",
    "https://zülip.example.org": "https://xn--zlip-0ra.example.org",
    "https://192.0.2.1": "https://192.0.2.1",
    "https://[2001:db8::1]:8443": "https://[2001:db8::1]:8443",
    "https://localhost:9991": "https://localhost:9991",  # a development realm
    "https://org": "https://org",
}


@pytest.mark.parametrize("site", SITES)
def test_every_site_a_client_can_use_is_read_as_written(tmp_path, site):
    path = tmp_path / "p.zuliprc"
    path.write_text(GOOD.replace(SITE, site), encoding="utf-8")
    assert ac.load_zuliprc(str(path)) == (site.rstrip("/"), "p@example.org", "K" * 32)
    assert sent_to(site) == f"{SITES[site]}/api/v1/users/me"


#: A site no request can go to, and what the client made of it before it was refused: an error
#: of httpx's or idna's (""), or a request to there.
NO_SITES = {
    "https://zulip.example.org:port": "",
    "https://zulip.example.org:80:90": "",
    "https://[2001:db8::1": "",
    "https://zulip.example.org\n  more": "",  # a line that goes on, as configparser reads it
    "https://xn--zlip-0ra.example_org": "",  # idna's error, which quotes the name
    "https://xn--99999999.example.org": "",
    "https://zulip.example.org:99999": "https://zulip.example.org:99999/api/v1/users/me",
    "https:///chat": "https:/chat/api/v1/users/me",
    "https://:8443": "https://:8443/api/v1/users/me",
    "https://zulip.example.org?x=1": "https://zulip.example.org/",
    "https://zulip.example.org/api/v1/?x=1": "https://zulip.example.org/api/v1/",
    "https://zulip.example.org/#x": "https://zulip.example.org/users/me#x/api/v1/",
    "https://<org>.zulipchat.com": "https://%3corg%3e.zulipchat.com/api/v1/users/me",
    "https://zulip.example.org ; ours": "https://zulip.example.org%20;%20ours/api/v1/users/me",
}


@pytest.mark.parametrize("site", NO_SITES)
def test_a_site_no_request_can_go_to_is_refused(tmp_path, site):
    path = tmp_path / "p.zuliprc"
    path.write_text(GOOD.replace(SITE, site).replace("K" * 32, DECOY))
    with pytest.raises(ValueError) as caught:
        ac.load_zuliprc(str(path))
    assert str(caught.value) == f"{path}: the Zulip site is not the address of one"
    assert caught.value.__context__ is None and DECOY not in shown(caught.value)
    if NO_SITES[site]:
        assert sent_to(site) == NO_SITES[site]
    else:
        with pytest.raises((httpx.InvalidURL, UnicodeError)):
            sent_to(site.replace("\n  ", "\n"))


@pytest.mark.parametrize("value", ["", f"{DECOY} {DECOY}", f"{DECOY}\n {DECOY}", f"{DECOY} ; old"])
@pytest.mark.parametrize("name", ["email", "key"])
def test_a_blank_or_broken_email_or_key_is_refused(tmp_path, name, value):
    was = {"email": "p@example.org", "key": "K" * 32}[name]
    path = tmp_path / "p.zuliprc"
    path.write_text(GOOD.replace(f"{name}={was}", f"{name}={value}"))
    with pytest.raises(ValueError) as caught:
        ac.load_zuliprc(str(path))
    assert str(caught.value) == f"{path}: the {name} in [api] is blank, or holds a space"
    assert DECOY not in shown(caught.value)
    with pytest.raises(ValueError, match="is blank, or holds a space"):  # a deactivation says so
        zp._zuliprc_email(path)


def test_an_email_and_a_key_on_the_next_line_are_read_without_its_end(tmp_path):
    """Such a file works: Zulip strips both (`validate_api_key`, "to protect users from trivial
    errors"), so it isn't refused, and the scripts' client sends neither with a line's end."""
    path = tmp_path / "p.zuliprc"
    path.write_text(GOOD.replace("email=", "email=\n  ").replace("key=", "key=\n  "))
    assert ac.load_zuliprc(str(path)) == (SITE, "p@example.org", "K" * 32)


def test_what_zulip_provision_writes_is_read_back(tmp_path):
    """The one writer of a bot's zuliprc in `out/`: the site is that of the zuliprc it was given,
    read here, and the e-mail and the key are Zulip's."""
    path = tmp_path / "alice" / "codex.zuliprc"
    for site in SITES:
        written = (site.rstrip("/"), "codex-alice-bot@example.org", "Ab1" * 10 + "Cd")
        zp.write_zuliprc(path, *written)
        assert ac.load_zuliprc(str(path)) == written


def test_zulip_provisions_own_read_of_a_bots_zuliprc_is_silent(bad, capsys):
    """It raises the reader's words, for the row's note: only a missing file holds no e-mail."""
    path, why = bad
    with pytest.raises(ValueError, match=f": {why}$") as caught:
        zp._zuliprc_email(path)
    assert DECOY not in shown(caught.value)
    assert zp._zuliprc_email(path.with_name("none.zuliprc")) == ""
    assert capsys.readouterr() == ("", "")


# -------------------------------------------------------------------------- the entry points


def run(script: str, *argv: str | pathlib.Path, env: dict[str, str] | None = None):
    """`script` as the admin bot's runner starts one (`-E -s -B -u`, its own environment), its
    stdout and stderr merged as the runner merges them."""
    base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"}
    done = subprocess.run(  # noqa: S603 - an argument list
        [sys.executable, "-E", "-s", "-B", "-u", str(ADMIN / script), *map(str, argv)],
        env={**base, **(env or {})}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert DECOY not in done.stdout, done.stdout
    assert "Traceback" not in done.stdout, done.stdout
    return done.returncode, done.stdout


def roster(tmp_path: pathlib.Path, text: str = ROSTER) -> pathlib.Path:
    path = tmp_path / "roster.csv"
    path.write_text(text)
    path.chmod(0o600)
    return path


def test_move_bots_zuliprc(bad, tmp_path):
    path, why = bad
    code, out = run("move_bots.py", "--roster", roster(tmp_path, "slug,email\n"),
                    "--zuliprc", path, "--to", "me")  # fmt: skip
    assert (code, out) == (2, f"move refused: {path}: {why}\n")


def test_move_bots_a_participant_bots_zuliprc(bad, tmp_path):
    path, why = bad
    keys = tmp_path / "out" / "carol"
    keys.mkdir(parents=True)
    path.rename(keys / f"{zp.BOT_KINDS[0]}.zuliprc")  # the first read
    good = tmp_path / "p.zuliprc"
    good.write_text(GOOD)
    code, out = run("move_bots.py", "--roster", roster(tmp_path), "--zuliprc", good,
                    "--to", "me", "--out-dir", tmp_path / "out")  # fmt: skip
    assert (code, out) == (2, f"move refused: {keys / zp.BOT_KINDS[0]}.zuliprc: {why}\n")


def test_move_bots_provisioner_zuliprc(bad, tmp_path, capsys):
    """Read only once the provisioner is found by ID: a fake realm answers that."""
    path, why = bad
    users = {
        "users/me": {"user_id": 1, "full_name": "Owner", "role": 100},
        "users/8": {"user": {"user_id": 8, "full_name": "zab-provisioner", "is_bot": False,
                             "is_active": True, "role": 400, "email": "p@example.org"}},
    }  # fmt: skip

    def answer(request: httpx.Request) -> httpx.Response:
        found = users.get(request.url.path.removeprefix("/api/v1/"))
        body = {"result": "success", **found} if found else {"result": "error", "code": "X"}
        return httpx.Response(200 if found else 404, content=json.dumps(body).encode())

    good = tmp_path / "p.zuliprc"
    good.write_text(GOOD)
    argv = ["--roster", str(roster(tmp_path, "slug,email\n")), "--zuliprc", str(good),
            "--to", "provisioner", "--provisioner-name", "zab-provisioner",
            "--provisioner-id", "8", "--provisioner-zuliprc", str(path)]  # fmt: skip
    assert move_bots.main(argv, transport=httpx.MockTransport(answer)) == 2
    assert capsys.readouterr() == ("", f"move refused: {path}: {why}\n")


def test_new_workshop(bad, tmp_path):
    path, why = bad
    (tmp_path / "fleet.pub").write_text(KEY + " zab-admin@server\n")
    code, out = run(
        "new_workshop.py", "--plan", "P-9", "--name", "mit-2027", "--region", "us-east-2",
        "--zuliprc", path, "--tag", "workshop=mit-2027", "--scope", "zab-role=test",
        "--instance-type", "m7a.2xlarge", "--github-org", "MathAgents",
        "--refserve-url", "https://files.example.org", "--admin-key", tmp_path / "fleet.pub",
        "--organizer", "3", "--admin", "1", "--ws-root", tmp_path / "ws",
        "--secrets", tmp_path / "secrets", "--public-key", tmp_path / "fleet.pub",
        "--request-dir", tmp_path / "requests", "--result", tmp_path / "result.json",
        "--dry-run",
    )  # fmt: skip
    assert (code, out) == (2, f"new_workshop.py: {path}: {why}\n")


def test_provision_repos(bad, tmp_path):
    path, why = bad
    code, out = run("provision_repos.py", "--roster", roster(tmp_path), "--zuliprc", path,
                    "--dry-run", env={"GH_TOKEN": "not-a-token"})  # fmt: skip
    assert (code, out) == (2, f"Zulip: {path}: {why}\n")


def test_roster_import(bad, tmp_path):
    """An e-mail change of a row on no record is checked against Zulip, with `--zuliprc`."""
    path, why = bad
    upload = tmp_path / "upload.csv"
    upload.write_text(ROSTER.replace("carol@", "carol2@"))
    code, out = run("roster_import.py", "--roster", roster(tmp_path), "--input", upload,
                    "--out-dir", tmp_path / "out", "--zuliprc", path, "--dry-run",
                    *scoped([]))  # fmt: skip
    assert code == 1
    assert out == (
        f"refused: carol: e-mail change: cannot check the old address: {path}: {why}\n"
        "nothing written\n"
    )


def test_zulip_provision(bad, tmp_path):
    path, why = bad
    code, out = run("zulip_provision.py", "--roster", roster(tmp_path), "--zuliprc", path,
                    "--out-dir", tmp_path / "out", "--dry-run")  # fmt: skip
    assert (code, out) == (1, f"zuliprc: {path}: {why}\n")


# ------------------------------------------------------------------------- the AWS config


def test_push_wakers_aws_config_is_named_never_quoted():
    """push_waker.py's AWS config is no secrets file (`aws_config` writes an ARN and settings),
    but an AWS config may hold keys, and `--check` reads whatever AWS_CONFIG_FILE the unit
    names: a parse error says its type alone (#523)."""
    good = push_waker.aws_config("arn:aws:iam::123456789012:role/zab-waker")
    assert push_waker.role_arn_of(good) == "arn:aws:iam::123456789012:role/zab-waker"
    for text, why in [
        (f"aws_secret_access_key = {DECOY}\n" + good, "MissingSectionHeaderError"),
        (good + f"aws_secret_access_key {DECOY}\n", "ParsingError"),
    ]:
        with pytest.raises(ValueError) as caught:
            push_waker.role_arn_of(text)
        assert str(caught.value) == f"the AWS config doesn't parse: {why}"
        assert caught.value.__context__ is None and DECOY not in shown(caught.value)
