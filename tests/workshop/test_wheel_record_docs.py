"""What the documents say of a fleet wheel's record (#1462 items 3 and 24; ADMIN §1.6, §2.6;
BOOTSTRAP §13.4): `deploy.sh`'s `place_wheel` records a wheel's SHA-256, on disk, before it
renames the wheel into place, so that no run of it, cut or failed, leaves a wheel no record
names. Documents only, each sentence held to the code it describes; the runs themselves are
`test_deploy_wheel_record`'s. A wheel that a release before 0.2.27 left with no record is
refused (#1462's last part), and the documents point to the refusal's own command for it."""

import pathlib
import re
import types

import pytest

from zab.admin import actions, kept

ROOT = pathlib.Path(__file__).resolve().parents[2]
DEPLOY = (ROOT / "workshop" / "adminserver" / "deploy.sh").read_text()
NOTES = "(CHANGELOG.md, 0.2.27's upgrade notes)"
WHEEL = "zulip_agent_bridge-0.2.27-py3-none-any.whl"


def words(*path: str) -> str:
    """A document's text, its lines joined: the sentences below are wrapped there."""
    return " ".join(ROOT.joinpath(*path).read_text().split())


def code(*path: str) -> str:
    """A program's text, each line's indent and comment mark dropped, its lines joined."""
    text = ROOT.joinpath(*path).read_text()
    return " ".join(re.sub(r"(?m)^\s*# ?", "", text).split())


def function(name: str) -> str:
    (body,) = re.findall(rf"^{name}\(\) \{{\n.*?^\}}\n", DEPLOY, re.S | re.M)
    return body


def recorded_first() -> None:
    """`place_wheel`'s order: the copy, its record and the record's `sync`, the stop where
    either fails, the rename, then `Placed …`; and the `already there` branch before all."""
    body = function("place_wheel")
    steps = [
        'note "$name is already there: SHA-256 $sha."',
        'as_user zab-admin tee "$f.new" <"$file" >/dev/null',
        'record wheel ",\\"wheel\\":\\"$name\\",\\"sha256\\":\\"$sha\\""',
        '&& sync -- "$OPT/deploys.jsonl" "$OPT"; } ||',
        'die "$name was not placed: $RECORD_OF failed (above).',
        'as_user zab-admin mv -f -T -- "$f.new" "$f"',
        'note "Placed $name for !rollout: SHA-256 $sha."',
    ]
    at = [body.index(step) for step in steps]
    assert at == sorted(at) and all(body.count(step) == 1 for step in steps), at
    assert body.count("record ") == 1 and body.count(" mv ") == 1


def test_admin_says_the_record_comes_first():
    """ADMIN §1.6, *Fleet wheels*: the record, on disk, before the placement; a run cut or
    failed between them leaves the record alone, and the same `--wheel` places the wheel; a
    record that fails stops the run; a release before 0.2.27 placed first."""
    recorded_first()
    said = (
        "It records each one's SHA-256 in `deploys.jsonl`, on disk, then places it in "
        "`releases/wheels/`: a run cut or failed between the two leaves the record and no "
        "wheel, and the same `--wheel` then places the wheel, recording it again; a record "
        "that fails stops the run before the wheel is placed. A release before 0.2.27 placed "
        "the wheel "
        "first, so a run of it cut between the two, or whose record failed, left a wheel no "
        f"record names {NOTES}. `!rollout` can name only a version whose wheel is there, and it, "
        "`!adopt-spare` and `push_config.py` read no wheel there that its record doesn't answer "
        "for (§2.6, *Rollout wheels*)."
    )
    assert said in words("docs", "ADMIN.md")
    assert "It copies them to `releases/wheels/`." not in words("docs", "ADMIN.md")


def test_admin_says_the_in_band_wheel_is_placed_as_wheel_places_it():
    """ADMIN §1.6, the apply's step 3: `--build-wheel` places through the same `place_wheel`."""
    recorded_first()
    assert DEPLOY.count('place_wheel "$wheel" "$WORK/$wheel" "$(sha256 <"$WORK/$wheel")"') == 1
    assert DEPLOY.count('place_wheel "$wheel" "$PAYLOAD/$wheel" "$wheel_sha"') == 1
    said = (
        "`--build-wheel`, the release's fleet wheel built as `zab-build` with the pinned "
        "backend, then recorded and placed for `!rollout` as `--wheel` places one (*Fleet "
        "wheels*, above), unless one is there"
    )
    assert said in words("docs", "ADMIN.md")


def test_admin_says_a_record_without_its_wheel_is_refused(tmp_path):
    """ADMIN §2.6, *Rollout wheels*: placed only by `deploy.sh`, by either caller; a version
    without a wheel there refused at plan time whatever the record holds, since `wheel_of`
    tests for the file and reads no record."""
    said = (
        "which only `deploy.sh` places, by `--wheel` or by `!upgrade-server`'s `--build-wheel`, "
        "recording it first from 0.2.27 on (§1.6). A version without a wheel there is refused "
        "at plan time, even where `deploys.jsonl` records one. So is a wheel there that no line "
        "of `deploys.jsonl` names (one copied by hand, or left by a release before 0.2.27; "
        "#1462), unopened, or one whose bytes aren't those its last line names (#1364), before "
        "any member of it is read. Each refusal ends with the one command that has `deploy.sh` "
        "place and record the wheel again (BOOTSTRAP §11)."
    )
    assert said in words("docs", "ADMIN.md")
    fleet = types.SimpleNamespace(release_pattern=re.compile(r"v[0-9.]+(rc[0-9]+)?"))
    with pytest.raises(actions.ActionError, match=re.escape(
        "no wheel for v0.3.1 on this server: deploy.sh --wheel first"
    )):  # fmt: skip
        actions.wheel_of(str(tmp_path), "v0.3.1", fleet)


def test_bootstrap_says_what_the_paste_after_a_killed_wheel_run_prints():
    """BOOTSTRAP §13.4, a killed wheel run: the command places and records the wheel, or says
    it is there; from 0.2.27 a wheel there has its record; an earlier release's kill between
    its rename and its record left one with none, which the bot refuses (#1462)."""
    recorded_first()
    said = (
        "with your command's `--repo` if it had one, which places the wheel and records it "
        "(`Placed …`), or says `… is already there` where the killed run had placed it. A "
        "release of 0.2.27 or later records the wheel before it places it, so a wheel it placed "
        "has its record. An earlier release's run killed between its rename and its record "
        "left the wheel without one: `… is already there` doesn't add it, and `!rollout` refuses "
        "the wheel, with the command that places and records it (§11)."
    )
    assert said in words("docs", "BOOTSTRAP.md")


def test_the_readmes_say_the_record_comes_first():
    """push_config's README: the wheels refused for their record, and why no run of `deploy.sh`
    since 0.2.27 leaves one without; the server's README: who writes, records and renames."""
    recorded_first()
    said = (
        "A wheel there that no line names, such as one copied by hand, is refused unopened (`… "
        "can't be checked: …, doesn't name it`, #1462), as is one whose line holds no SHA-256 "
        "(`… holds no SHA-256`); a file over 64 MiB is refused unread. Each refusal ends with "
        "the one command that has `deploy.sh` place and record the wheel again (BOOTSTRAP §11). "
        "Since 0.2.27 `deploy.sh` records a wheel before it "
        "places it, so no run of it, cut or failed, leaves such a wheel; an earlier release's "
        "run cut between its rename and its record, or whose record failed, could " + NOTES + "."
    )
    assert said in words("workshop", "admin", "README.md")
    said = (
        "once root has checked its SHA-256, `zab-admin` writes it, root records that SHA-256 "
        "in `/opt/zab-admin/deploys.jsonl` and syncs it to disk, and `zab-admin` renames the "
        "wheel into place, since root never works by name in a directory another user owns: a "
        "run cut or failed before the rename leaves at most the record, and the same `--wheel` "
        "again records the wheel and places it."
    )
    assert said in words("workshop", "adminserver", "README.md")


def test_the_readers_say_a_cut_record_leaves_no_wheel():
    """`kept.recorded_sha256` and push_config's: one comment, word for word, for one rule."""
    said = (
        "Since #1462 item 24, deploy.sh stops such a run before it places the wheel; a wheel an "
        "earlier deploy.sh placed before a cut record counts as one placed by hand, unless "
        "another whole record names it."
    )
    for path in (("src", "zab", "admin", "kept.py"), ("workshop", "admin", "push_config.py")):
        text = code(*path)
        assert said in text and "(the wheel counts as one placed by hand" not in text, path


def test_the_apply_helper_says_a_failed_wheel_run_places_none_unrecorded():
    """upgradehelper's module doc and its comment at the `--build-wheel` run."""
    recorded_first()
    text = code("src", "zab", "admin", "upgradehelper.py")
    assert "a failed build changes nothing" not in text
    assert (
        "built as `zab-build` with the pinned backend, recorded, then placed for `!rollout`, "
        "unless one is there (a run that fails places no wheel without its record, #1462 item "
        "24, and a wheel for a release not yet running is harmless)"
    ) in text
    assert (
        "a run that fails places no wheel without its record (deploy.sh's `place_wheel`, #1462 "
        "item 24), and a wheel for a release not yet running is harmless"
    ) in text


def test_the_laptop_line_names_no_line_of_the_servers():
    """`wheel_left`: no release's server half says a wheel is placed and gives a line that
    records it (#1462 item 30), so after a deploy whose wheel's run failed the line has one next
    step, the paste, right where the server printed `Placed …` too (item 27)."""
    (line,) = [x for x in function("wheel_left").splitlines() if "may not be placed" in x]
    assert "lines above" not in line and "earlier release" not in line
    assert line.endswith(
        "The command below places it, or says it is already there. Once any cause above is "
        'fixed, paste:"'
    )


def test_bootstrap_quotes_the_wheels_lines_as_they_are_printed():
    """§11's `Placed …` with its SHA-256 (#1462 item 33), and §13.4 step 5's next step after
    `… is there with other content` (item 34)."""
    recorded_first()
    text = words("docs", "BOOTSTRAP.md")
    assert (
        "It ends with `Placed zulip_agent_bridge-X.Y.Z-py3-none-any.whl for !rollout: SHA-256 "
        "<hex>.`" in text
    )
    assert "-py3-none-any.whl for !rollout.`" not in text
    assert 'die "$name is there with other content"' in function("place_wheel")
    assert (
        "or stops with `… is there with other content`, having changed nothing: the server's "
        "wheel is not your build. Where `!rollout vX.Y.Z all`'s plan then refuses the wheel, do "
        "what that line says (§11). Otherwise roll that version out to no VM until you know why "
        "the two differ:" in text
    )
    assert "is damaged (why): move it aside" in kept._damaged(f"d/{WHEEL}", "why")


def test_bootstrap_says_what_the_refusals_command_does():
    """§11, *If `!rollout` or `!adopt-spare` ever refuses a wheel*: the bot's words it quotes, its
    command's two ends, and the `--wheel` in it, §11's own on that release (#1462)."""
    text = words("docs", "BOOTSTRAP.md")
    start = text.index("**If `!rollout` or `!adopt-spare` ever refuses a wheel that is there**")
    said = text[start : text.index("**Then seal `~/zab-admin/secrets`**", start)]
    unnamed = kept.not_as_placed(str(ROOT / "pyproject.toml"))  # a file that no record names
    assert "can't be checked: " in unnamed and ", doesn't name it: " in unnamed
    assert "`… can't be checked: …, doesn't name it`" in said and "`… is damaged (…)`" in said
    command = kept._again(WHEEL)[:-1].split("`", 1)[1]
    begins, ends = 'cd ~/zab-vX.Y.Z && ssh -t "$HOST" ', " --wheel vX.Y.Z"
    assert f"`{begins}…{ends}`" in said
    here = command.replace("v0.2.27", "vX.Y.Z")
    assert here.startswith(begins) and here.endswith(ends)
    assert " -t /var/lib/zab-admin/releases " in here and "`/var/lib/zab-admin/releases/`" in said
    placing = 'workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --wheel '
    assert f'~/zab-"$V"/{placing}"$V"' in text and here.endswith(f" && {placing}vX.Y.Z")
    assert "`git -C ~/zab worktree add --detach ~/zab-vX.Y.Z vX.Y.Z`" in said
    # after a stop, the bot's line says which is left: an older release's `--wheel`, cut between
    # its rename and its record, leaves this refusal again (Codex round 3 on #1724)
    left = (
        "do what its line says now: this command again, or, for `no wheel for vX.Y.Z on this "
        "server: deploy.sh --wheel first`, that release's `--wheel` alone"
    )
    assert left in said


def entry_words() -> str:
    """The entry, its lines joined: its fragment while it exists; once the version PR's
    `tools/changelog.py assemble` has moved it into CHANGELOG.md and deleted the fragment, the
    one release's section that holds it (#1514's Codex, round 2)."""
    if (ROOT / "changelog.d" / "1462-wheel-record.md").exists():
        return words("changelog.d", "1462-wheel-record.md")
    title = "**`deploy.sh` records a fleet wheel before it places it**"
    sections = re.split(r"(?m)^## ", (ROOT / "CHANGELOG.md").read_text())
    (section,) = [s for s in sections if title in s and re.match(r"[0-9]+\.[0-9]+\.[0-9]+", s)]
    return " ".join(section.split())


def test_one_changelog_entry_says_the_wheels_lines():
    """0.2.27's notes: one entry for #1462 items 3 and 24 (#1505's fragment folded in), whose
    quotes are the lines `deploy.sh` and the bot print."""
    assert not (ROOT / "changelog.d" / "1462-wheel-left.md").exists()
    entry = entry_words()
    deploy = " ".join(DEPLOY.split())
    for quoted, printed in (
        ("`… was not placed: its record, …, failed (above). Once its cause is fixed, run the "
         "same deploy.sh --wheel, or !upgrade-server, again`",
         "Once its cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again"),
        ("`may not be placed, or be recorded and not placed`",
         "may not be placed, or be recorded and not placed"),
        ("`only its wheel, … was not placed`", None),
    ):  # fmt: skip
        assert quoted in entry, quoted
        assert printed is None or printed in deploy, printed
    assert (
        "no wheel for {version} on this server: deploy.sh --wheel first"
        in (ROOT / "src" / "zab" / "admin" / "actions.py").read_text()
    )
    assert "`no wheel for vX.Y.Z on this server: deploy.sh --wheel first`" in entry
    assert "a release before 0.2.27 still places the wheel first" in entry
