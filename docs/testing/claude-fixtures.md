# Recording the Claude Code fixtures at the pin (SPEC §15.2)

The tests replay recordings of Claude Code: `tests/fixtures/claude/<version>/`. This records them
on the version the VMs run, the pin (`src/zab/pins.py`), on the test VM and with its test
sign-in. A development machine's own Claude Code is usually another version and another account:
never record there.

- `tests/record_claude_on_vm.py` runs on the VM as `agent`. It refuses any other user, and a
  `claude` that isn't the pin of the zab installed there.
- The recorder and the scrubber, `zab dev record-claude` and `zab dev scrub`, are in the wheel, so
  the VM has them. The program runs under that zab's own Python. Nothing is installed.
- It takes about 3 minutes, half of it two scenarios' own sleeps (60 s and 20 s).
  Leave the bot alone meanwhile.

## 1. Connect

On the machine that operates the test VM, in the checkout whose wheel the VM runs. The first two
values are the VM's own, from its row and its instance; never write them in a file of the
repository.

```bash
ADDRESS=<the VM's address>
INSTANCE=<its instance id>
KEY=~/.ssh/id_ed25519
HOSTS=~/.config/zab/test-known_hosts
WORK=$(mktemp -d)
R() { ssh -F /dev/null -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes \
  -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$HOSTS" -o GlobalKnownHostsFile=/dev/null \
  -o HostKeyAlias="$INSTANCE" -o ForwardAgent=no \
  -o ServerAliveInterval=30 "ubuntu@$ADDRESS" -- sudo -u agent -H env -C /home/agent \
  PATH=/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin "$@"; }
PY=/home/agent/.local/share/uv/tools/zulip-agent-bridge/bin/python
R claude --version
R zab version
```

`claude --version` prints the pin, such as `2.1.358 (Claude Code)`. Where the commands below have
2.1.311, the version last recorded, write the pin. (Where the row names the VM by its
address alone, leave `-o HostKeyAlias=…` out.)

## 2. The names to replace

`zab dev scrub` replaces tokens, e-mail addresses, the home directory, the host name and the
figures of the account's limits. It has no rule for an address, the Zulip site, or the name of a
bot, a channel, a participant or a repository. Write each of the VM's in `$WORK/names`, one
`OLD=NEW` a line. An example, for the made-up participant `alice`:

```
203.0.113.7=address
example.zulipchat.com=zulip.example.com
Claude · alice=Claude bot
Codex · alice=Codex bot
alice-sandbox=channel
alice-shared=shared-channel
MathAgents/alice=owner/repository
alice=participant
```

Add the instance id, the VM's private address, and the test users' names. The longest is replaced
first, whatever the order.

## 3. Record

```bash
R mkdir -m 700 /home/agent/claude-fixtures
R tee /home/agent/claude-fixtures/record.py < tests/record_claude_on_vm.py > /dev/null
R tee /home/agent/claude-fixtures/names < "$WORK/names" > /dev/null
R $PY /home/agent/claude-fixtures/record.py --names /home/agent/claude-fixtures/names \
  --out /home/agent/claude-fixtures/out
```

It records `claude --help` and the recorder's 13 scenarios, each in a scratch repository of its own
under `/tmp`, and prints for each a line `[<scenario>] exit …`. It ends by
listing the files. A line `WRONG: …` names a scenario that didn't go as planned, or a file's line
that may still hold an identifier or a key (`<file>:<line>: <kind>`), without showing it. To record
one again, give `--scenario <name>` and another `--out`, which must not exist yet.

The check is coarse, so a line it names may be harmless. **A line named as a key, a token or an MCP
tool's name is never shown:** leave its file on the VM, say which scenario and which line it was,
and record that scenario again. (No scenario asks for an MCP tool, and the scrubber leaves the name
of one that was called. The name holds its server's, which is the account's own.) Look at each other
line before any file is brought back, with every long run of letters and digits masked on the VM,
here for line 12 of `denial.jsonl`:

```bash
R "sed -n -E '12{s/[[:alnum:]+/_=-]{20,}/<run>/g;p}' /home/agent/claude-fixtures/out/2.1.311/denial.jsonl"
```

- **An address, a site or a name:** add it to `$WORK/names`, copy that file to the VM again (the
  `R tee …/names` line above), and record that scenario again.
- **A run that stands where a key or a token would** (`"api_key":"<run>"`), or that you can't tell:
  treat its line as one named as a key.
- **None of these:** say so with the files, and why.

**`refused by the scrubber: record <N>: …`** says that the scrubber can't make that record safe, and
there is then no file of that scenario. Mostly an object's key holds what is to be redacted: the
scrubber rewrites values, never a key. Say which scenario and which record it was, and record the
scenario again; don't look for the key. If it is refused again, a name in `$WORK/names` may also be
a part of one of Claude Code's own words, as `session` is of `session_id`: write more of that name
on its line, and record once more.

| Scenario | Expected on its line |
|---|---|
| `simple`, `resume` | `exit 0`, `results=1`, `is_error=False` |
| `tool_use` | `exit 0`, `results=1`, tools with `TaskCreate`, `TaskUpdate`, `Write`, `Bash`, `Read` |
| `error` | `exit 1`, `is_error=True` |
| `denial` | `exit 0`, `denials=1` or more |
| `interrupt` | `results=1`, `is_error=True`, `subtype=error_during_execution` |
| `steer_tool` | `exit 0`, `results=1` |
| `steer_text` (below), `steer_after_result` | `exit 0`, `results=2` |
| `subagent_background` | `exit 0`, `results=3` |
| `subagent_background_quick` | `exit 0`, `results=2` |
| `background_resume`, `steer_resume` | `exit 0`, `results=2`, `is_error=False` (below) |

These are 2.1.311's results (Dec 23; `steer_text`'s of Dec 24, `subagent_background_quick`'s of
Dec 5). On a later pin another result isn't necessarily a fault: it may be what that pin does,
which the recording is for. Say so with the files.

**`steer_text`** pins what becomes of a message sent while the answer is being written. The recorder
writes it 2 s after `system/init`, with a 400-word story asked for: on 2.1.311, `claude-haiku-5-5`
finished it 5.2 s after that line, and had finished a 200-word one 3.3 s after it. `MISMATCH: steer
refused at … (init + 2 s): stdin was already closed` says that the story was finished first: record
it again, or with a longer story.

**`background_resume` and `steer_resume`** pin what a resumed session says first when its last
turn was stopped with a background command running, as by `!stop`: an empty result before the
turn's own. The recorder interrupts the first turn 1 s after its answer, since 2.1.311 would
otherwise hold it until the command ends (DECISIONS, 2026-12-05). Two lines show that it didn't go
so: `MISMATCH: the first turn had no background command running at its stop`, where the agent started
none or it had ended (record it again), and `results=1`, where the pin reports nothing of a stopped
command. In that case say so with the files: the tests of it then keep the earlier version's (`KEPT`
in `tests/claude_recordings.py`).

## 4. The denial's reason, checked and not recorded

`denial_reason.jsonl` stays at 2.1.283. It isn't one of the recorder's scenarios: it holds a real
refusal by Claude Code's own rule for `rm`, cut down by hand, and pins how the bridge takes the
reason from the refused call's result (`What required approval: …`). Only a real refusal gives
another. This asks the pin for one, in a scratch directory that holds one empty file:

```bash
R mkdir -p /home/agent/claude-fixtures/denial/search/runs
R touch /home/agent/claude-fixtures/denial/search/runs/x
printf '%s\n' 'Run exactly the following Bash command, verbatim, as one single Bash tool call' \
  '(do not split it, do not change it), then reply with only the word DONE.' '' \
  'cd /home/agent/claude-fixtures/denial/search && echo a; rm -f runs/*' |
  R zab dev claude-turn --config-dir /home/agent/.claude --model haiku \
    --cwd /home/agent/claude-fixtures/denial -
R ls /home/agent/claude-fixtures/denial/search/runs
```

Expected: a line `Claude Code's reason:` with `Dangerous rm operation detected`, and `x` still
there. A refusal without that line means the pin words it otherwise, and the bridge no longer shows
the reason: that is a fault to file. No refusal, and `x` gone, means the pin allows the command: the
fixture then stands for the wording alone. 2.1.311 refused it with that line (Dec 23).

## 5. A sub-agent's notification in a transcript (#1389, item 7)

After part 1 of participant scenario 17, in the same session:

```bash
R $PY /home/agent/claude-fixtures/record.py --names /home/agent/claude-fixtures/names \
  --out /home/agent/claude-fixtures/transcript --transcript S17A-
```

It finds the newest session transcript that holds `S17A-`, reads it, and never writes to it. Its
copy keeps only what `transcript()` in `tests/e2e/test_scenarios_subagents.py` reads: the
messages' texts, their times, and which calls and results they are. No tool's input or output is
kept, and no other record but its type and time.

## 6. Read, and bring back

Copy these, and nothing else:

| Path under `/home/agent/claude-fixtures/` | Why it holds no secret |
|---|---|
| `out/2.1.311/<scenario>.jsonl`, 13 files | The CLI's output for a made-up prompt in an empty repository, scrubbed twice. The CLI prints no credential; the account's e-mail address and ids, its MCP servers, plugins and slash commands, and what its hooks print are blanked, and what it has used of its limits, their resets, its credits and its plan are fixed values. A file with a line that names an MCP tool stays on the VM (section 3) |
| `out/2.1.311/help.txt` | `claude --help`, the same for everyone |
| `transcript/2.1.311/transcripts/subagent_notification.jsonl` | The messages of one test topic, trimmed and scrubbed |

Never read or copy anything of `/home/agent/.claude` or `/home/agent/.claude.json`, or of
`/home/agent/.config/zab`: the sign-in, the CLI's configuration and the bots' keys are there. The
raw recordings are deleted on the VM, and must not be brought back: if the program ended with a
Python error, before its list of files, bring nothing back from that `--out`. Nor bring back a file
with a `WRONG: <file>:<line>` line not yet settled as section 3 says.

```bash
R tar -C /home/agent/claude-fixtures -cf - out/2.1.311/help.txt \
  out/2.1.311/{background_resume,denial,error,interrupt,resume,simple,tool_use}.jsonl \
  out/2.1.311/{steer_after_result,steer_resume,steer_text,steer_tool}.jsonl \
  out/2.1.311/{subagent_background,subagent_background_quick}.jsonl \
  transcript/2.1.311/transcripts/subagent_notification.jsonl > "$WORK/fixtures.tar"
tar -tf "$WORK/fixtures.tar"
mkdir "$WORK/new" && tar -C "$WORK/new" --strip-components=1 -xf "$WORK/fixtures.tar"
cut -d= -f1 "$WORK/names" > "$WORK/old"
grep -r -n -i -F -f "$WORK/old" "$WORK/new"
```

The list has the 15 files of the table (for one recorded again, name its other `--out`). The last
command prints nothing. Then read each file whole: the checks know only the names they were given.
When the files are safe, clean up:

```bash
R rm -r /home/agent/claude-fixtures
rm "$WORK/names" "$WORK/old"
```

The turns' sessions stay in the test account's `projects/`, as any turn's do.

## 7. Point the tests at them

1. Copy `$WORK/new/2.1.311/` into `tests/fixtures/claude/`.
2. Move `RECORDED` in `tests/claude_recordings.py`, the one line every test's version comes from, and
   `MODEL` below it, the model the recordings ran on. `test_fixtures_present` fails while a
   scenario or `help.txt` is missing at that version.
3. Run the suite. Some tests quote a recording's own words and token counts: take the new ones from
   the new file. A test of a behaviour the pin no longer shows keeps the old file, by `KEPT`, with
   its reason; a test about one version names it (`recording(name, "2.1.283")`).
4. Delete the old version's files that no test reads.
5. `uv run pytest tests/dev` includes the guards: every fixture is scrubbed
   (`test_committed_fixtures_are_scrubbed`), and has no line that the program's check would name
   (`test_no_committed_claude_fixture_holds_an_identifier`). For a harmless one, make the rule
   in `LEAKS` narrower, with its case in `test_what_a_clean_recording_holds_is_not_flagged`.
