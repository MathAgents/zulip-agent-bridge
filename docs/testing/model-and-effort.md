# `!model` and `!effort` on a test VM, by hand

What these commands answer in a topic (SPEC §7.9; #1529, #1588), checked by hand on a test VM:
no scenario of `tests/e2e/` reads the note `(the default for new topics is …)`. The note shows
only where a topic's value differs from the configured default; a topic with none set has the
agent's own default, and that changes with no change of zab: a test VM's Codex reported
`gpt-6.2-sol` at `medium` one day and `gpt-6.3-astra` at `low` two days later, so that the note
showed on `!model ""` and `!effort ""` in the first run and on `!effort ""` alone in the second.
So this list first reads the agents' own defaults, then configures others.

Code spans are quoted as Zulip renders them. Send one message at a time, each after the answer
to the one before, as the test user in the test participant's channel.

## 1. Read the agents' own defaults

In a new topic:

| Send | Read |
|---|---|
| `@codex say hello in one line`, `@claude say hello in one line` | both turns end `✅` |
| `@codex !model ""` | **C**, the first code span, without `(default)`: Codex's own model |
| `@codex !effort ""` | **E**, likewise: Codex's own effort for that model |
| `@claude !model ""` | **M**, likewise: the account's own Claude model |

## 2. Configure defaults that differ from them

| Default | Value | Unless |
|---|---|---|
| Codex's model, **DC** | `gpt-6.2-astra` | C is that: then `gpt-6.3-astra` |
| Codex's effort, **DE** | `xhigh` | E is that: then `high` |
| Claude's model, **DM** | `claude-opus-5-5` | M is that: then `claude-fable-5-2` |
| Claude's effort | `low` | never: Claude Code doesn't report its own, so it takes no note |

On the VM, as `agent`, with the values chosen:

```bash
cd ~/.config/zab
test -e config.toml.before-defaults || cp -p config.toml config.toml.before-defaults
sed -i -e '/^\[backends\.codex\]/,/^\[/{s/model = "[^"]*"/model = "gpt-6.2-astra"/;s/effort = "[^"]*"/effort = "xhigh"/}' \
  -e '/^\[backends\.claude\]/,/^\[/{s/model = "[^"]*"/model = "claude-opus-5-5"/;s/effort = "[^"]*"/effort = "low"/}' config.toml
grep '^defaults' config.toml
systemctl --user restart zab.service
```

`grep` prints two lines, Codex's and Claude's, each with its new `model` and `effort`. Run again
with other values, the block keeps the first copy, the one section 5 puts back.

## 3. The answers

In a new topic, **T**. First `@codex say hello in one line` and `@claude say hello in one line`,
then:

| Send | Expected |
|---|---|
| `@codex !model` | ``model: `DC` `` |
| `@codex !effort` | ``effort: `DE` `` |
| `@claude !model` | ``model: `DM` `` |
| `@claude !effort` | ``effort: `low` `` |
| `@codex !model ""` | ``model: `C` `` |
| `@codex !model` | ``model: `C` (the default for new topics is `DC`)`` |
| `@codex !effort ""` | ``effort: `E` `` |
| `@codex !effort` | ``effort: `E` (the default for new topics is `DE`)`` |
| `@codex !session` | its line of settings starts ``model: `C` (the default for new topics is `DC`) · effort: `E` (the default for new topics is `DE`)`` |
| `@claude !model ""` | ``model: `M` `` |
| `@claude !model` | ``model: `M` (the default for new topics is `DM`)`` |
| `@claude !effort ""` | ``effort: `default` `` |
| `@claude !effort` | ``effort: `default` `` |

The reply to a command that sets or clears a value has no note; the question after it has it,
where the value is known and isn't the configured default.

An agent that can't use its configured model starts the topic on its own, and answers `!model`
there with the note from the start: choose another DC or DM. `!model ""` adds
`· effort reset to the new model's default (previous effort unsupported)` where the agent's own
model doesn't take the topic's effort.

### After a turn

A reset, or another model, takes effect at the topic's next turn, and `!model` then still names
what that turn ran on. In another new topic, **U**, first `@codex say hello in one line` and
`@claude say hello in one line`, then:

| Send | Expected |
|---|---|
| `@claude !model ""` | ``model: `M` `` |
| `@claude say hello again in one line` | the turn's status line names **M** (before #1588's reset mark: DM) |
| `@claude !model` | ``model: `M` (the default for new topics is `DM`)`` |
| `@codex !model ""` | ``model: `C` ``, with the addition above where C doesn't take the topic's effort |
| `@codex say hello again in one line` | the status line names **C** |
| `@codex !model` | ``model: `C` (the default for new topics is `DC`)`` |
| `@codex !model DC`, with DC's value | ``model: `DC` `` |
| `@codex say hello once more in one line` | the status line names **DC** |
| `@codex !model` | ``model: `DC` `` |

## 4. After a restart

In a second new topic, **S**: `@codex !new --effort low say hello in one line` and
`@claude !new --effort high say hello in one line`. Send the table's four commands for S once
before the restart: the answers are the same. Then `systemctl --user restart zab.service`
on the VM, and once the bridge answers `!status` in a direct message:

| Topic | Send | Expected, as before the restart |
|---|---|---|
| T | `@claude !effort` | ``effort: `default` `` (before #1588: ``effort: `low` ``, the configured one) |
| S | `@claude !effort` | ``effort: `high` (the default for new topics is `low`)`` |
| S | `@claude !model` | ``model: `DM` `` |
| S | `@codex !effort` | ``effort: `low` (the default for new topics is `DE`)`` |
| S | `@codex !model` | ``model: `DC` `` |
| T | `@claude !model` | ``model: `default` ``: the bridge learns the name of Claude's own model from a turn or a check |
| T | `@codex !model`, `@codex !effort` | as before the restart: C and E, each with the note (before #1588's reset mark: DC and DE) |
| T | `@claude say hello again in one line` | the turn's status line names **M**, not DM, and ends ``· effort default``, or names no effort where the model takes none |
| T | `@codex say hello again in one line` | the status line names **C** at effort **E**, not DC at DE: the resets of section 3, which no turn had used before the restart |
| T | `@codex !model` | ``model: `C` (the default for new topics is `DC`)`` |

## 5. Put the configuration back

```bash
cd ~/.config/zab && mv config.toml.before-defaults config.toml
systemctl --user restart zab.service
```
