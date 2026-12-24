"""A2's e-mail part and the addresses hidden from the provisioner's key (#1589), offline: the
part as before when none is hidden, its refused form when some are, with the count the harness
reads itself and never shows, a count that can't be read, and the summary's lines in each form."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import re
import sys
import traceback
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from e2e.admin import conftest
from e2e.admin import test_scenarios_2_bot as a2
from e2e.admin.fakes import FakeZulip
from e2e.admin.harness.chat import Plan, Refused
from e2e.harness.config import CHECKOUT
from e2e.harness.recorder import Recorder
from e2e.harness.report import Report, ScenarioResult, Timing, combine
from e2e.harness.zulip_user import TestUser
from zab.zulip.client import ZulipError

sys.path.insert(0, str(CHECKOUT / "workshop" / "admin"))
import roster_import as ri  # the workshop scripts' own directory, as their tests have it

PART = "test_a2_e_mail_changes"
#: A human whose address the key can't see, as Zulip lists one, recognisable in any output.
NAME, ID = "Quillon Vantablack", 918273
PLACEHOLDER, VISIBLE = f"user{ID}@zulip.example", "visible.person@example.org"
B_EMAIL = "zab-tester2@zulip.example"
ROWS = [a2.row(a2.A, a2.A_EMAIL, "us-east-1"), a2.row(a2.B, B_EMAIL, "us-east-1")]
REBIND = (
    f"refused: {a2.B}: e-mail change of a row bound to Zulip user 12: a rebind (ADMIN §2.5), "
    "which a deployer does by hand until stage 3"
)
TABLE = "participant  invite        zulip id\n-----------  ------------  --------\n"


def listing(hidden: int) -> list[dict]:
    """A visible human, a bot whose address is hidden, a user of a server before feature level
    163 (no `delivery_email`), then `hidden` humans who hide theirs, the first deactivated."""
    users = [
        {"user_id": 12, "full_name": "Ada Visible", "email": "user12@zulip.example",
         "delivery_email": VISIBLE, "is_bot": False, "is_active": True},
        {"user_id": 21, "full_name": "Some bot", "email": "bot21@zulip.example",
         "delivery_email": None, "is_bot": True, "is_active": True},
        {"user_id": 13, "full_name": "Old Server", "email": "old@example.org", "is_bot": False},
    ]  # fmt: skip
    return users + [
        {"user_id": ID + n, "full_name": f"{NAME} {n}", "email": f"user{ID + n}@zulip.example",
         "delivery_email": None, "is_bot": False, "is_active": n > 0}
        for n in range(hidden)
    ]  # fmt: skip


class Client:
    """`zab-tester`'s client: the uploads, `GET /invites` listing `invites` (none at first),
    `DELETE invites/<id>` revoking one; and the harness's own retries (`TestUser.retrying`), on
    a clock that only their pauses move (`naps`)."""

    retrying, every = TestUser.retrying, 3.0

    def __init__(self, sent: list[str]) -> None:
        self.client, self.sent, self.uploads = self, sent, {}
        self.invites: list[dict] = []
        self.now, self.naps = 0.0, []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.naps.append(seconds)
        self.now += seconds

    async def upload(self, name: str, data: bytes) -> str:
        self.uploads[name] = list(csv.DictReader(io.StringIO(data.decode())))
        return f"/user_uploads/{name}"

    async def request(self, method: str, endpoint: str, **params) -> dict:
        self.sent.append(f"{method} {endpoint}")
        if (method, endpoint) == ("GET", "invites"):
            return {"invites": list(self.invites)}
        assert method == "DELETE" and endpoint.startswith("invites/"), (method, endpoint)
        self.invites = [i for i in self.invites if endpoint != f"invites/{i['id']}"]
        return {}


class Bot:
    """The e2e bot as the part meets it, each command kept (`sent`): the import refuses B's
    rebind, and A's change with the lines `refuses` (none: applied); `!provision zulip` reports
    the row's address not on Zulip, and leaves the invitations `later` open. `!roster show`
    answers `shows`, or else the row's address."""

    def __init__(self, refuses: str = "", *, shows: str = "") -> None:
        self.sent: list[str] = []
        self.user, self.refuses, self.email, self.plans = Client(self.sent), refuses, a2.A_EMAIL, 0
        self.shows, self.later = shows, []

    def plan(self, command: str, text: str) -> Plan:
        self.plans += 1
        n = f"P-{self.plans}"
        return Plan(n, a2.E2E.name, command, f"!approve {n} abc123", "abc123", text)

    def provisioned(self) -> str:
        cells = f"{a2.A}   not on Zulip  -\n\n"
        return TABLE + cells + a2.NOT_ON_ZULIP.format(slug=a2.A, email=self.email)

    async def request(self, command: str) -> Plan:
        self.sent.append(command)
        if command == f"!provision zulip {a2.A}":
            return self.plan(command, self.provisioned())
        name = re.fullmatch(r"!roster import\n\[(.+)\]\(/user_uploads/\1\)", command).group(1)
        rows = {r["slug"]: r for r in self.user.uploads[name]}
        if rows[a2.B]["email"] != B_EMAIL:
            raise Refused({"id": 1, "content": f"❌ refused\n```\n{REBIND}\n```"})
        if self.refuses:
            raise Refused({"id": 2, "content": f"❌ refused\n```\n{self.refuses}\n```"})
        plan = self.plan(command, "roster import: 0 added, 1 changed, 0 removed, 1 unchanged\n"
                         "plain change: not on Zulip, and no open invitation")  # fmt: skip
        plan.targets = [rows[a2.A]["email"]]
        return plan

    async def approve(self, plan: Plan) -> tuple[dict, str]:
        self.sent.append(plan.approve)
        if plan.command.startswith("!roster import"):
            self.email = plan.targets[0]
        else:
            self.user.invites += self.later
        return {}, f"✅ **{plan.id}** · applied\n{plan.text}"

    async def ask(self, command: str, pattern: str) -> dict:
        self.sent.append(command)
        return {"content": self.shows or f"**{a2.A}**\nemail: {self.email}"}


def part(monkeypatch, bot: Bot, row: ScenarioResult, read, closing=None, clients=None) -> list:
    """The part run with `bot`, and `read` answering the provisioner's `GET /users`: its users,
    or a whole answer (a dict); its client's `close()` raises `closing`. The provisioner's
    calls, each `(zuliprc, method, endpoint)`. `clients` gets each of its clients, whose
    `closed` counts its `close()`s."""
    calls = []

    class Provisioner(FakeZulip):
        async def request(self, method: str, endpoint: str, **p) -> dict:
            calls.append((self.path, method, endpoint))
            answer = read()
            return answer if isinstance(answer, dict) else {"members": answer}

        async def close(self) -> None:
            self.closed += 1
            if closing is not None:
                raise closing

    def client(path: Path) -> Provisioner:
        made = Provisioner(11)
        made.path, made.closed = path, 0
        if clients is not None:
            clients.append(made)
        return made

    monkeypatch.setattr(a2, "talk", lambda user, rigged, where, topic: bot)
    monkeypatch.setattr(a2, "zulip_client", client)
    monkeypatch.setitem(conftest.DONE, "roster", {"rows": ROWS})
    monkeypatch.setitem(conftest.DONE, "provisioned", {})
    rig = SimpleNamespace(provisioner_zuliprc=Path("/rig/provisioner.zuliprc"))
    asyncio.run(a2.test_a2_e_mail_changes(scenario=row, tester=bot.user, rigged=None,
                                          admin_rig=rig, nonce="n"))  # fmt: skip
    return calls


def imported(name: str) -> str:
    return f"!roster import\n[{name}](/user_uploads/{name})"


#: The part's commands with no hidden address, as it sent them before #1589.
PLAIN = [imported("zab-b.csv"), imported("zab-a.csv"), "!approve P-1 abc123",
         f"!roster show {a2.A}", "GET invites", f"!provision zulip {a2.A}", "!approve P-2 abc123",
         "GET invites", imported("zab-a-back.csv"), "!approve P-3 abc123",
         f"!roster show {a2.A}"]  # fmt: skip
#: With some: no approval of A's change, and nothing to change back.
REFUSED = [imported("zab-b.csv"), imported("zab-a.csv"), f"!roster show {a2.A}", "GET invites",
           f"!provision zulip {a2.A}", "!approve P-1 abc123", "GET invites"]  # fmt: skip
NOTES = [f"{a2.B}: refused as a rebind; {a2.A}: a plain change, applied",
         f"{a2.A}: !provision zulip reported it not on Zulip, and invited nobody",
         f"{a2.A}: changed back, a plain change"]  # fmt: skip
FORM = f"{PART} in its refused form: 2 humans hide their addresses from the provisioner's key"


def test_with_no_hidden_address_the_part_runs_as_before(monkeypatch):
    """The commands, the CSVs and the notes as before #1589, the bot and the visible human
    counted as none; the count read once, `GET /users` with the provisioner's zuliprc."""
    bot, row = Bot(), ScenarioResult(2, "Roster", label="A2")
    calls = part(monkeypatch, bot, row, lambda: listing(0))
    assert bot.sent == PLAIN and row.notes == NOTES and row.forms == []
    emails = {n: [r["email"] for r in rows] for n, rows in bot.user.uploads.items()}
    assert emails == {"zab-b.csv": [a2.A_EMAIL, a2.B_EMAIL2], "zab-a.csv": [a2.A_EMAIL2, B_EMAIL],
                      "zab-a-back.csv": [a2.A_EMAIL, B_EMAIL]}  # fmt: skip
    assert calls == [(Path("/rig/provisioner.zuliprc"), "GET", "users")]


def test_with_hidden_addresses_the_part_runs_its_refused_form(monkeypatch):
    """Two hidden, one of them deactivated: A's change refused with that count's exact line,
    the row unchanged, `!provision zulip` on A's own address, nothing changed back; the form
    and the count in the row's `forms`."""
    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2))
    row = ScenarioResult(2, "Roster", label="A2")
    part(monkeypatch, bot, row, lambda: listing(2))
    assert bot.sent == REFUSED and bot.email == a2.A_EMAIL and row.forms == [FORM]
    assert row.notes == [
        f"{a2.B}: refused as a rebind; {a2.A}: its change refused, row unchanged",
        f"{a2.A}: !provision zulip reported it not on Zulip, and invited nobody",
        f"{a2.A}: nothing to change back",
    ]
    assert a2.refused_form(1) == (
        f"{PART} in its refused form: 1 human hides their address from the provisioner's key"
    )


@pytest.mark.parametrize(
    "line",
    [a2.HIDDEN.format(slug=a2.A, count=1), REBIND.replace(a2.B, a2.A)],
    ids=["the-products-count", "another-refusal"],
)
def test_a_refusal_without_the_harness_count_fails_the_part(monkeypatch, line):
    """The line must carry the harness's own count: the product's 1 against the harness's 2,
    or another refusal, fails the part, the form already named."""
    bot, row = Bot(line), ScenarioResult(2, "Roster", label="A2")
    with pytest.raises(AssertionError, match="not refused with the line for 2"):
        part(monkeypatch, bot, row, lambda: listing(2))
    assert row.forms == [FORM] and not row.notes


def test_another_refused_line_fails_the_part_and_its_address_is_not_shown(monkeypatch):
    """#1594: the harness's line must be the refusal's only `refused:` line. With B's row
    refused too, the part fails, saying how many there were and each, its address replaced."""
    line, other = a2.HIDDEN.format(slug=a2.A, count=2), f"refused: {a2.B}: alice@example.com"
    bot, row = Bot(f"{line}\n{other}"), ScenarioResult(2, "Roster", label="A2")
    with pytest.raises(AssertionError) as failed:
        part(monkeypatch, bot, row, lambda: listing(2))
    shown = [line, f"refused: {a2.B}: <address>"]
    assert str(failed.value) == (
        f"{a2.A}: not refused with the line for 2 alone: '❌ refused', then 2 refused: line(s): "
        f"{shown}"
    )


#: How the part fails without a count
COULD_NOT = "the provisioner's key could not count hidden addresses"


def test_a_count_that_cant_be_read_fails_the_part_before_the_change(monkeypatch):
    """Fail closed: neither form runs without a count, and the failure names Zulip's code or
    the exception's type alone, never what it quotes; an error that is not transient is not
    retried, and nothing is chained to the failure (#1594)."""
    quoting = RuntimeError(f"member {NAME} at {PLACEHOLDER}")
    for raised, why in ((ZulipError("UNAUTHORIZED", 401), "Zulip UNAUTHORIZED (HTTP 401)"),
                        (quoting, "RuntimeError")):  # fmt: skip
        bot, row = Bot(), ScenarioResult(2, "Roster", label="A2")

        def read(raised=raised):
            raise raised

        with pytest.raises(LookupError) as failed:
            part(monkeypatch, bot, row, read)
        assert str(failed.value) == f"{COULD_NOT}: {why}" and bot.user.naps == []
        assert failed.value.__context__ is None and failed.value.__cause__ is None
        assert bot.sent == [imported("zab-b.csv")] and not row.forms and not row.notes


def test_a_transient_error_on_the_count_is_retried(monkeypatch):
    """#1594: a 429 on the first read, then the listing: read again after the harness's first
    pause, and the refused form as before."""
    failures = [ZulipError("RATE_LIMIT_HIT", 429)]

    def read():
        if failures:
            raise failures.pop()
        return listing(2)

    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2))
    row = ScenarioResult(2, "Roster", label="A2")
    assert len(part(monkeypatch, bot, row, read)) == 2 and bot.user.naps == [6.0]
    assert bot.sent == REFUSED and row.forms == [FORM]


def test_every_client_of_the_count_is_closed(monkeypatch):
    """#1430: each try makes a client of its own, closed whether its read failed or not."""
    failures, clients = [ZulipError("RATE_LIMIT_HIT", 429), httpx.ReadTimeout("x")], []

    def read():
        if failures:
            raise failures.pop()
        return listing(0)

    part(monkeypatch, Bot(), ScenarioResult(2, "Roster", label="A2"), read, clients=clients)
    assert [c.closed for c in clients] == [1, 1, 1]


@pytest.mark.parametrize("status", [401, 503])
def test_an_unknown_code_of_zulips_is_never_shown(monkeypatch, caplog, status):
    """#1430: a server could put part of the listing into its answer's `code`: in no failure, and
    in no line of a retry's log."""
    monkeypatch.setattr(a2, "COUNT_S", 0.5)

    def read():
        raise ZulipError(NAME, status)

    failed = failure(monkeypatch, Bot(), read)
    assert str(failed) == f"{COULD_NOT}: Zulip error of another code (HTTP {status})"
    assert bool(caplog.text) is (status == 503) and NAME not in caplog.text + everything(failed)


def test_the_replys_check_shows_a_bounded_part_of_it():
    """#1430: pytest showed the reply as the check's argument, and the message had no bound."""
    said = "❌ refused, UNSHOWN\n" + "\n".join(f"refused: row {n} " + "x" * 900 for n in range(40))
    with pytest.raises(AssertionError) as failed:
        a2.only_refusal(said.replace("UNSHOWN", "y" * 900 + "UNSHOWN"), 2)
    message = str(failed.value)
    assert "then 40 refused: line(s): ['refused: row 0 " in message and len(message) < 2000

    def scenario(reply):
        a2.only_refusal(reply[0], 2)

    with pytest.raises(AssertionError) as failed:
        scenario(["❌ x\nmore of the reply\nrefused: y"])
    shown = str(failed.getrepr(style="long"))
    assert "a2.only_refusal(reply[0], 2)" in shown and "def only_refusal(" not in shown


def test_a_count_still_failing_at_count_s_fails_the_part(monkeypatch):
    """#1594: a timeout on every read, retried until `COUNT_S` (made small here), then the part
    fails closed before A's change, naming the error's type. Past ten reads the fake answers
    another error: a retry without its bound fails here, and never hangs."""
    monkeypatch.setattr(a2, "COUNT_S", 10.0)
    tries = []

    def read():
        tries.append(1)
        raise RuntimeError("unbounded") if len(tries) > 10 else httpx.ReadTimeout("timed out")

    bot, row = Bot(), ScenarioResult(2, "Roster", label="A2")
    with pytest.raises(LookupError) as failed:
        part(monkeypatch, bot, row, read)
    assert str(failed.value) == f"{COULD_NOT}: ReadTimeout"
    assert bot.user.naps == [6.0, 4.0] and len(tries) == 3
    assert bot.sent == [imported("zab-b.csv")] and not row.forms


def test_the_count_shows_no_name_address_or_id(monkeypatch, capsys, caplog):
    """The run's summary is posted on pull requests: nothing the part writes, sends or prints
    holds the hidden users' names, addresses or IDs, nor the visible one's address."""
    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2))
    row = ScenarioResult(2, "Roster", label="A2")
    part(monkeypatch, bot, row, lambda: listing(2))
    out = capsys.readouterr()
    written = [json.dumps(asdict(row)), *bot.sent, json.dumps(bot.user.uploads), out.out, out.err,
               caplog.text]  # fmt: skip
    for secret in (NAME, PLACEHOLDER, str(ID), str(ID + 1), VISIBLE, "Ada Visible"):
        assert not [w for w in written if secret in w], secret


#: Every name and address of `listing(2)`, and its hidden humans' IDs: the others' are too
#: short to look for in text
SECRETS = [NAME, str(ID), str(ID + 1)] + [
    str(u[k]) for u in listing(2) for k in ("full_name", "email", "delivery_email") if u.get(k)
]


def failure(monkeypatch, bot: Bot, read, closing=None) -> BaseException:
    """How the part fails with `bot` and `read` (`part`), caught here, where no local holds
    the listing."""
    try:
        part(monkeypatch, bot, ScenarioResult(2, "Roster", label="A2"), read, closing)
    except BaseException as exc:
        return exc
    raise AssertionError("the part passed")


def everything(exc: BaseException) -> str:
    """All that a failure can show: pytest's long traceback with each frame's locals, as
    `--showlocals` prints it, then the whole repr of each local of each frame, of the failure
    and of what is chained to it, shown or not (pytest cuts a repr, and drops a suppressed
    context)."""
    out = [str(pytest.ExceptionInfo.from_exception(exc).getrepr(style="long", showlocals=True))]
    chain = [exc]
    while chain:
        e = chain.pop()
        out += [repr(e), *(repr(dict(f.f_locals)) for f, _ in traceback.walk_tb(e.__traceback__))]
        chain += [c for c in (e.__cause__, e.__context__) if c is not None]
    return "\n".join(out)


def test_no_failure_of_the_part_shows_the_listing(monkeypatch):
    """#1594: each failure the part can raise, the count's and the later ones', in each form,
    and nowhere in it a name, an address or an ID of the listing. It takes about a second,
    nearly all of it pytest's rendering of the ten failures, which reads the part's module again
    for each frame it shows: that rendering is what it checks."""
    hidden = a2.HIDDEN.format(slug=a2.A, count=2)

    def raising(exc: BaseException):
        def read():
            raise exc

        return read

    changed = Bot(hidden, shows=f"email: {a2.A_EMAIL2}")
    left = Bot(hidden)
    left.later = [{"id": 8, "email": a2.A_EMAIL}]
    quoting = RuntimeError(f"member {NAME} at {PLACEHOLDER}")
    cases = [  # (the bot, the read, what its client's close() raises, the failure's type)
        (Bot(), raising(quoting), None, LookupError),  # the read fails, quoting a member
        (Bot(), lambda: listing(2), RuntimeError("close"), LookupError),  # close() after it
        (Bot(), lambda: [*listing(2), f"{NAME} 9"], None, LookupError),  # a member, no dict
        (Bot(), lambda: {"users": listing(2)}, None, LookupError),  # an answer without members
        (Bot(), raising(httpx.ReadTimeout("timed out")), None, LookupError),  # past COUNT_S
        (Bot(a2.HIDDEN.format(slug=a2.A, count=1)), lambda: listing(2), None, AssertionError),
        (Bot(), lambda: listing(2), None, pytest.fail.Exception),  # applied though hidden
        (changed, lambda: listing(2), None, AssertionError),
        (left, lambda: listing(2), None, AssertionError),  # an invitation open after it
        (Bot(REBIND.replace(a2.B, a2.A)), lambda: listing(0), None, Refused),  # the plain form
    ]
    for bot, read, closing, kind in cases:
        failed = failure(monkeypatch, bot, read, closing)
        assert type(failed) is kind, (kind, failed)
        shown = everything(failed)
        assert not [s for s in SECRETS if s in shown], (kind, str(failed)[:200])


def test_an_invitation_to_the_rows_address_is_revoked_before_and_fails_after(monkeypatch):
    """#1594: in the refused form the invitations are those to the row's own address: one open
    before `!provision zulip` is revoked, one open after it fails the part."""
    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2))
    bot.user.invites = [{"id": 7, "email": a2.A_EMAIL}, {"id": 9, "email": a2.A_EMAIL2}]
    part(monkeypatch, bot, ScenarioResult(2, "Roster", label="A2"), lambda: listing(2))
    assert bot.sent == [*REFUSED[:4], "DELETE invites/7", *REFUSED[4:]]
    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2))
    bot.later = [{"id": 8, "email": a2.A_EMAIL}]
    with pytest.raises(AssertionError, match=f"an invitation to {a2.A}'s address is open"):
        part(monkeypatch, bot, ScenarioResult(2, "Roster", label="A2"), lambda: listing(2))


def test_a_row_changed_though_refused_fails_the_part(monkeypatch):
    """#1594: the row's new address shown fails the part, though the answer names its old one
    too."""
    shows = f"**{a2.A}**\nemail: {a2.A_EMAIL2}\nnotes: was {a2.A_EMAIL}"
    bot = Bot(a2.HIDDEN.format(slug=a2.A, count=2), shows=shows)
    with pytest.raises(AssertionError, match=f"{a2.A}'s e-mail changed"):
        part(monkeypatch, bot, ScenarioResult(2, "Roster", label="A2"), lambda: listing(2))


@pytest.mark.parametrize("count", [1, 2])
def test_hidden_is_roster_imports_own_refusal(count):
    """#1594: `HIDDEN` for `count` is `email_change`'s refusal word for word, with `main`'s
    `refused: ` before it, from a listing that holds so many hidden humans (and a bot whose
    address is hidden, which is not counted): a change of the product's words fails here,
    offline; two, since a plural of the product's would pass at one (#1430)."""
    users = [
        {"user_id": 1, "full_name": "Alice", "email": "alice@example.com",
         "delivery_email": "alice@example.com", "is_bot": False},
        {"user_id": 3, "full_name": "A bot", "email": "bot3@zulip.example",
         "delivery_email": None, "is_bot": True},
    ]  # fmt: skip
    users += [{"user_id": 10 + n, "full_name": f"Bob {n}", "email": f"user{10 + n}@zulip.example",
               "delivery_email": None, "is_bot": False} for n in range(count)]  # fmt: skip
    checks = ri.LiveChecks("provisioner.zuliprc", "MathAgents", {"workshop": a2.E2E.name})
    checks._admin = lambda: SimpleNamespace(users=lambda: users, invites=list, close=list)
    change = ri.Change("email", a2.A_EMAIL, a2.A_EMAIL2)
    _, why = ri.email_change(a2.A, {"slug": a2.A, "email": a2.A_EMAIL}, change, checks)
    assert f"refused: {why}" == a2.HIDDEN.format(slug=a2.A, count=count)


def summary(monkeypatch, tmp_path: Path, hidden: int) -> list[str]:
    """The summary's lines as run.py writes them: the part's row through pytest's report
    file, A1 and A2 required, every part of each passed."""
    rec = Recorder(titles={1: "Bot basics", 2: "Roster"}, labels={1: "A1", 2: "A2"})
    rec.expect(2, [PART])
    refuses = a2.HIDDEN.format(slug=a2.A, count=hidden) if hidden else ""
    part(monkeypatch, Bot(refuses), rec.row(2), lambda: listing(hidden))
    rec.finish(1, "test_a1", "passed", 1.0, "")
    rec.finish(2, PART, "passed", 1.0, "")
    rec.report().write(tmp_path / "pytest.json")
    ran = Report.read(tmp_path / "pytest.json")
    ran.title, ran.required = "Admin end-to-end", [1, 2]
    return ran.markdown().splitlines()


def results(lines: list[str]) -> list[str]:
    """The table's Result cells, row by row."""
    return [ln.split(" | ")[2] for ln in lines if ln.startswith("| A")]


def test_the_verdict_and_required_lines_name_the_form(monkeypatch, tmp_path):
    """And A2's Result cell marks it, A1's as before (#1594)."""
    lines = summary(monkeypatch, tmp_path, 2)
    assert lines[0] == "## Admin end-to-end: PASS (2 passed, 0 failed, 0 skipped)"
    assert [ln for ln in lines if ln.startswith("Required:")] == [f"Required: A1, A2 ({FORM})"]
    details = [ln for ln in lines if ln.startswith("- **A2. Roster** (passed): ")]
    assert len(details) == 1 and f": {FORM}; {a2.B}: refused as a rebind" in details[0]
    assert results(lines) == ["✅ pass", "✅ pass · ⚠️ another form"]
    lines = summary(monkeypatch, tmp_path, 0)
    assert lines[0] == "## Admin end-to-end: PASS (2 passed, 0 failed, 0 skipped)"
    assert [ln for ln in lines if ln.startswith("Required:")] == ["Required: A1, A2"]
    assert results(lines) == ["✅ pass", "✅ pass"]


def test_a_row_not_completely_run_names_its_form(monkeypatch):
    """A2 neither required nor completely run, as `--scenarios A2,A5` leaves it (its rename's
    part skipped): its line under "Not completely run", where such a row has no Details line,
    names the form."""
    rec = Recorder(titles={2: "Roster"}, labels={2: "A2"})
    rename, why = "test_a2_a_duplicate_and_a_rename_are_refused", "needs launched"
    rec.expect(2, [rename, PART])
    part(monkeypatch, Bot(a2.HIDDEN.format(slug=a2.A, count=2)), rec.row(2), lambda: listing(2))
    rec.finish(2, rename, "skipped", 0.0, why)
    rec.finish(2, PART, "passed", 1.0, "")
    ran = rec.report()
    ran.title = "Admin end-to-end"
    lines = [ln for ln in ran.markdown().splitlines() if ln.startswith("- **A2. Roster**")]
    assert lines == [f"- **A2. Roster** (skipped: {rename}): {rename}: {why}; {FORM}"]


def test_a_merged_row_keeps_both_halves_forms():
    a = ScenarioResult(2, "Roster", forms=["x"])
    assert combine(a, ScenarioResult(2, "Roster", forms=["y"])).forms == ["x", "y"]


def test_a_key_this_harness_doesnt_know_is_refused(tmp_path):
    """#1594: a key a newer harness wrote, in the report, a row or a timing, is refused, never
    dropped (a row without its `forms` would read as the plain form), naming the key and the
    newer side."""
    path = tmp_path / "r.json"
    timing = Timing("reply", 1.0)
    written = Report(commit="abc", results=[ScenarioResult(2, "Roster", timings=[timing])])
    for where, kind in (([], "Report"), (["results", 0], "ScenarioResult"),
                        (["results", 0, "timings", 0], "Timing")):  # fmt: skip
        data = json.loads(json.dumps(asdict(written)))
        node = data
        for key in where:
            node = node[key]
        node["colour"] = "blue"
        path.write_text(json.dumps(data), encoding="utf-8")
        with pytest.raises(ValueError) as refused:
            Report.read(path)
        assert str(refused.value) == (
            f"{path} was written by a newer harness than this one: {kind} key(s) colour unknown "
            "here; read it with the harness that wrote it"
        )
    written.write(path)
    assert Report.read(path) == written
