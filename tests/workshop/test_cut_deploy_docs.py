"""What BOOTSTRAP §13.4 tells a deployer after a cut deploy, and before a downgrade to a release
before 0.2.27 (#1464; #1482's design review, form (C)): documents only, each line held to the
code. After a cut past the switch by a TERM or a hang-up, the lines the cut run printed (#1456's,
tested in `test_deploy_recovery`); after a kill, stop there. `deploy.sh`'s refusals of a release
it won't build again print no command, and the one read before such a downgrade needs no root.
The modes that would finish a killed deploy or remove such a release are #1483."""

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEPLOY = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
HELPER = (ROOT / "src" / "zab" / "admin" / "upgradehelper.py").read_text()
BOOTSTRAP = (ROOT / "docs" / "BOOTSTRAP.md").read_text()
ADMIN = (ROOT / "docs" / "ADMIN.md").read_text()
UNITS = ROOT / "workshop" / "adminserver"
SERVICES = re.findall(r"^SERVICES=\((.*?)\)\n", DEPLOY, re.S | re.M)[0].split()
HELPERS = [
    "zab-admin-config.service",
    "zab-admin-upgrade-plan.service",
    "zab-admin-upgrade.service",
]


def function(name: str) -> str:
    (body,) = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", DEPLOY, re.S | re.M)
    return body


def fenced_after(marker: str) -> list[str]:
    """The lines of the first fenced block after `marker` in BOOTSTRAP."""
    rest = BOOTSTRAP[BOOTSTRAP.index(marker) :]
    start = rest.index("```sh\n") + len("```sh\n")
    lines = rest[start : rest.index("```", start)].splitlines()
    return [line.strip() for line in lines if line.strip()]


def test_the_read_before_a_legacy_downgrade_is_the_one_the_document_gives():
    """The review's C3 and C8: the read names the long-running services of `SERVICES`, the
    starter's service and the three root helpers, by `ActiveState` and the start time, against
    `current`'s change time; it needs no root and changes nothing. The helpers are oneshots, so
    a running one reads `activating`, never `active` (the review's F1)."""
    (line,) = fenced_after("**A downgrade to a release before 0.2.27**")
    long_running = [s for s in SERVICES if s.endswith(".service")] + ["zab-admin-starter.service"]
    assert long_running == ["zab-admin-bot.service", "zab-admin-collector.service",
                            "zab-console.service", "zab-waker.service",
                            "zab-admin-starter.service"]  # fmt: skip
    assert line == (
        'ssh "$HOST" \'stat -c %Z /opt/zab-admin/current; systemctl show --timestamp=unix -p '
        f"Id,ActiveState,ExecMainStartTimestamp {' '.join(long_running + HELPERS)}'"
    )
    assert not re.search(r"\b(sudo|flock|rm|kill)\b", line)
    for helper in HELPERS:
        unit = (UNITS / helper).read_text()
        assert "Type=oneshot" in unit and "RemainAfterExit" not in unit, helper
    words = " ".join(BOOTSTRAP.split())
    for said in ("each of the last three units says `ActiveState=inactive` or "
                 "`ActiveState=failed`;",
                 "each of the first five that says anything else started after the first "
                 "line's time: its `ExecMainStartTimestamp=@<seconds>` is larger;",
                 "no command you or another organizer started on the server through "
                 "`/opt/zab-admin/current` before that time still runs."):  # fmt: skip
        assert said in words, said


#: Each line BOOTSTRAP §13.4 tells a deployer to expect, as quoted there, and the text in the
#: code that prints it (`deploy.sh`, or the upgrade's plan helper)
QUOTED = [
    ("`Using the finished install of …`", DEPLOY, 'note "Using the finished install of $V,'),
    ("(`… has no marker: …`)", DEPLOY, "has no marker: a build cut before its end"),
    ("(`… has no marker: a build cut before its end, or a tree an older deploy.sh built, …`)",
     DEPLOY, "has no marker: a build cut before its end, or a tree an older deploy.sh built,"),
    ("(`… names a release that isn't here: …`)", DEPLOY, "names a release that isn't here: "),
    ("(`… does not read as …`)", DEPLOY, "does not read as a"),
    ("(`… is not root's alone, …`)", DEPLOY, "is not root's alone, as a finished release is"),
    ("`vX.Y.Z is built on <host> from <commit>, not <commit>: …`", DEPLOY,
     '"$V is built on $HOST from ${BASH_REMATCH[1]}, not $commit: '),
    ("(`… not the release the server runs`)", HELPER, '"not the release the server runs"'),
    ("`… already runs …: deploy without --bootstrap`", DEPLOY,
     'die "$HOST already runs $running: deploy without --bootstrap"'),
    # the rollback of *After an applied upgrade* (#1482's review)
    ("`vX.Y.Z: no such tag (a branch is never deployed)`", DEPLOY,
     'die "$v: no such tag (a branch is never deployed)"'),
    ("`Note: this deploy.sh is not vX.Y.Z's …`", DEPLOY,
     'note "Note: this deploy.sh is not $V\'s.'),
]  # fmt: skip


def test_each_line_the_documents_quote_is_one_the_code_prints():
    """#1482's design review, C8: what the bullet and the section quote is printed by the code."""
    words = " ".join(BOOTSTRAP.split())
    for quoted, code, printed in QUOTED:
        assert quoted in words, quoted
        assert printed in code, printed


def test_the_last_line_after_a_cut_by_a_term_is_the_one_admin_quotes():
    """After a cut past the switch by a TERM or a hang-up, the deployer runs the lines the cut run
    printed (#1482's design review, C9's first item). Their last line, with a hold kept and
    without one, is the one ADMIN §2.4 step 6 quotes; the lines before it, for a cut in each
    phase after the switch, are `test_deploy_recovery`'s (#1422, #1456)."""
    words = " ".join(ADMIN.split())
    notes = re.findall(r'note "(The bots\' restart is left to you[^"]*)"', function("kept_note"))
    assert len(notes) == 2, notes
    for note in notes:
        quoted = (
            note.replace("$OPT", "/opt/zab-admin")
            .replace("$m", "zab.admin.inflight")
            .replace("$by", "<HH:MM>Z")
            .replace("$KEPT", "<ID>")
        )
        assert f"`{quoted}`" in words, quoted


def test_deploy_shs_refusals_print_no_command():
    """#1482's design review, C1 and C8: a release `deploy.sh` won't build again is refused with
    what to do in words, BOOTSTRAP §13.4 named, and no command: no removal, no gate."""
    laptop = DEPLOY[DEPLOY.index("  # A release built on HOST once is used as it is") :]
    laptop = laptop[: laptop.index("  base=${since:-$running}")]
    texts = [laptop, function("release_state"), function("tree_is_roots"), function("build")]
    lines = [line for text in texts for line in text.splitlines() if re.search(r'\bdie "', line)]
    marker = [line for line in lines if "#1464" in line]
    assert len(marker) == 4, marker  # the laptop's, `other`, `broken` and `tree_is_roots`
    for refusal in marker:
        assert not re.search(r"\b(sudo|flock|rm -|bash -c)\b", refusal), refusal
        assert "BOOTSTRAP §13.4" in refusal, refusal
    assert "GATE_SH" not in DEPLOY and "gone_line" not in DEPLOY


def test_the_bullet_says_stop_after_a_kill_and_names_the_modes_issue():
    """#1482's design review, C2: after a kill past the switch, stop there and change nothing;
    what ends it is the next deploy; the modes are #1483, with no release promised; the bullet
    gives no root block and names no `--downgrade`."""
    words = " ".join(BOOTSTRAP.split())
    bullet = words[words.index("**A `deploy.sh` that doesn't end after a Ctrl-C**") :]
    bullet = bullet[: bullet.index("- **A release without the check, a downgrade's target")]
    assert "--downgrade" not in bullet and "sudo install" not in bullet
    assert "**Stop there, and change nothing.** Don't go back to the release before" in bullet
    assert (
        "That version can't be deployed on this server until #1483; any other version can."
        in bullet
    )
    assert "inflight --hold" not in bullet


#: The rollback's deploy line runs `deploy.sh` only from a worktree at the tag's commit (#1483)
AT_TAG = '[ "$(git -C ~/zab-"$V" rev-parse HEAD)" = "$(git -C ~/zab rev-parse "$V^{commit}")" ] && '


def rollback_blocks() -> list[list[str]]:
    """The fenced blocks of the rollback's two cases, from the first case to *What either case's
    `deploy.sh` prints*, each as its stripped lines."""
    cases = BOOTSTRAP[BOOTSTRAP.index("**`~/zab's vX.Y.Z: <commit>`.**") :]
    cases = cases[: cases.index("**What either case's `deploy.sh` prints.**")]
    blocks = re.findall(r"```sh\n(.*?)```", cases, re.S)
    return [[line.strip() for line in block.splitlines() if line.strip()] for block in blocks]


def test_the_rollback_runs_nothing_from_the_public_clone():
    """#1482's review, round 3: the rollback's second case deploys the published commit with
    `~/zab`'s own `deploy.sh` of `$V`, the public clone bare as its `--repo`, whose tags
    `verify_tag` reads by their full names and checks. Nothing of the clone is checked out,
    checked by hand or run: the one check by hand there is of `~/zab`'s tag (#1483)."""
    case = BOOTSTRAP[BOOTSTRAP.index("**`not ~/zab's vX.Y.Z: <commit>`.**") :]
    case = case[: case.index("**What either case's `deploy.sh` prints.**")]
    block = rollback_blocks()[3]
    assert block[1] == (
        'P=$(mktemp -d "$HOME/zab-rollback-$V.XXXXXX") && git clone -q --bare "$PUBLIC" "$P"'
    )
    assert block[-1].startswith(AT_TAG + '~/zab-"$V"/workshop/adminserver/deploy.sh --repo "$P" ')
    assert '"$P"/' not in case and "checkout" not in case
    assert set(re.findall(r"git -C (\S+) (?:tag -v|verify-tag|for-each-ref)", case)) == {"~/zab"}
    assert 'obj=$(g rev-parse --verify --quiet "refs/tags/$v")' in DEPLOY  # by its full name


def test_the_rollback_checks_zabs_tag_before_each_worktree_of_it():
    """#1483, item 26: in each case, `~/zab-$V`'s `deploy.sh` runs on the deployer's machine
    before it checks anything, so §6.5's check of `~/zab`'s tag comes first, as a block of its
    own, which also runs where `~/zab-$V` exists already, and again after the missing tag's
    fetch. The deploy line then runs only from a worktree at the tag's commit."""
    lines = {line.strip() for line in BOOTSTRAP.splitlines()}
    (check,) = {line for line in lines if line.startswith('G=$(git -C ~/zab verify-tag "$V" ')}
    assert check == fenced_after("### 6.5 A new region, end to end")[2]  # §6.5's own line
    worktree = '[ -d ~/zab-"$V" ] || git -C ~/zab worktree add --detach ~/zab-"$V" "$V"'
    blocks = rollback_blocks()
    assert len(blocks) == 4 and blocks[0] == blocks[2] == [check], blocks
    assert blocks[1][0] == worktree and blocks[3][0].startswith("PUBLIC="), blocks
    for block in (blocks[1], blocks[3]):
        assert block[-2:] == [worktree, block[-1]] and block[-1].startswith(AT_TAG), block
        assert block[-1].endswith(' --downgrade "$V"'), block
    words = " ".join(BOOTSTRAP.split())
    assert "Where it prints nothing, stop, and deploy nothing:" in words
    assert (
        "`~/zab` has no tag `$V` yet, so run `git -C ~/zab fetch -q origin --tags`, then the check"
        " again." in words
    )
    assert "`fatal: invalid reference: vX.Y.Z`" not in words  # the worktree after the check


def test_the_in_band_setup_checks_its_tag_before_its_worktree():
    """PR #1502's review, B2: §13.4's in-band setup makes `~/zab-$RUNNING`, whose `ssh-rule.sh`,
    `deploy.sh --review`, `render_policy.py` and `upgrade.py` then run, from `~/zab`'s tag. §6.5's
    check, for `RUNNING`, ends the block that sets it; the worktree is the next block, after what
    to do where the check prints nothing. The adminserver README checks its `v0.2.9` the same
    way, on the line before that tag's worktree."""
    six_five = fenced_after("### 6.5 A new region, end to end")[2]
    rest = BOOTSTRAP[BOOTSTRAP.index("Either way, set it in this shell for the steps below") :]
    blocks = re.findall(r"```sh\n(.*?)```", rest, re.S)[:2]
    first, second = ([line.strip() for line in b.splitlines() if line.strip()] for b in blocks)
    assert first[1].startswith("RUNNING=") and first[2] == six_five.replace("$V", "$RUNNING")
    worktree = (
        '[ -d ~/zab-"$RUNNING" ] || git -C ~/zab worktree add --detach ~/zab-"$RUNNING" "$RUNNING"'
    )
    assert len(first) == 3 and second == [worktree], (first, second)
    assert BOOTSTRAP.count(worktree) == 1
    between = " ".join(rest[rest.index(blocks[0]) + len(blocks[0]) : rest.index(blocks[1])].split())
    assert (
        'Where it prints nothing, stop: `git -C ~/zab tag -v "$RUNNING"` says why (§9). Where'
        " that says `error: tag 'vX.Y.Z' not found.`, run `git -C ~/zab fetch -q origin --tags`,"
        " then the check again." in between
    )
    readme = (UNITS / "README.md").read_text().splitlines()
    at = readme.index(
        "git -C ~/zab worktree add --detach ~/zab-v0.2.9 v0.2.9     # the last release you signed"
    )
    assert readme[at - 1] == six_five.replace('"refs/tags/$V"', "refs/tags/v0.2.9").replace(
        '"$V"', "v0.2.9"
    )
