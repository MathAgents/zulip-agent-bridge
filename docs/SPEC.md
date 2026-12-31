# zab — Zulip Agent Bridge: specification

Status: describes v0.2.30.

This document is the source of truth for the bridge. Section numbers are stable: cite them in commits and pull requests ("SPEC §7.4"). `#NNN` is an issue or pull request of the private repository where zab is developed (CONTRIBUTING.md; D37). The words *must*, *should* and *may* are used in the RFC 2119 sense. *Phase 1* is the bridge as first built, for a workshop in October 2026, with the amendments since folded in; §18 lists what is deferred, and §16 the history.

Items marked **VERIFY** are protocol or server details that were taken from documentation and have not been confirmed against the versions in use. Check each one against the installed CLI or the Zulip server before relying on it, and record the result in `docs/DECISIONS.md`. A settled item gives its result here instead, and cites its row of the verification log there.

**Scope.** This document specifies the bridge (`zab run`), the sentinel (§13.5), the waker (§13.4) and the file links to turn snapshots (§10.7, §11.3). The rest of a workshop deployment has documents of its own: the admin server, its bots, console and starter in `docs/ADMIN.md`; the files host in `workshop/files/README.md`; the waker's installation in `workshop/waker/README.md`.

---

## 0. Summary

zab lets a person drive coding agents (OpenAI Codex and Claude Code) running on their own machines from Zulip:

- a Zulip **channel** is a project (a git repository);
- a **topic** is one agent session;
- in each topic the bot posts a **session card**, one **status message** per turn (edited as work proceeds), and the agent's **final answer** as an ordinary message.

zab runs on the agent's machine and accepts no connections. It talks to Zulip over HTTPS and, where file links are on (§10.7), pushes turn snapshots to GitHub with git over SSH. For personal use there is no server to run: Zulip is the only shared component. That is what makes it replicable: each person runs their own bridge on their own machines, and all their transcripts land in one searchable place.

zab has two kinds of users:

1. **People on their own machines** (personal use): a laptop, a workstation or a server, with one bot per agent per machine, each owned by its person (`zab init`, §5.3; §3's diagram).
2. **Workshops:** each participant has a cloud VM that runs both agents, which the organizers provision and run from an admin server (§0.1; `docs/ORGANIZERS.md` is their guide).

### 0.1 Deployments

A personal deployment is the one machine of §3. A workshop adds shared servers around its participants' VMs:

```
                         ┌──────────────── Zulip org ────────────────┐
                         │ participants' channels and DMs;           │
                         │ the organizers' and admins' channels      │
                         └─────▲─────────────────────────────▲───────┘
                         HTTPS │                       HTTPS │
┌──────────────────────────────┴──┐      ┌───────────────────┴───────────────────────┐
│ participant VM, one each        │ SSH  │ admin server (docs/ADMIN.md)              │
│  zab: one bot per agent         │◄─────┤  admin bots: plan → approval → apply      │
│  zab sentinel (§13.5)           │      │  collector → console (read-only web)      │
│  codex app-server, claude -p    │ EC2  │  waker (§13.4) → starter: StartInstances  │
│  idle stop: a timer, powers off │◄─────┤  EC2 API: launch, stop, start, retire     │
└──────────────┬──────────────────┘      └───────────────────┬───────────────────────┘
 git over SSH: │ turn snapshots (§10.7)                      │ repositories,
               ▼                                             ▼ invitations
┌────────────────────────────────────────────────────────────────────────────────────┐
│ GitHub <org>: the participants' repositories, and their refs/zab/turns/*           │
└──────────────────────────────────────────────▲─────────────────────────────────────┘
                              fetch, read-only │ token
┌──────────────────────────────────────────────┴─────────────────────────────────────┐
│ files host (workshop/files/README.md): https://files.<domain>/<repo>/<sha>/<path>  │
└────────────────────────────────────────────────────────────────────────────────────┘
```

- **The participant VM** runs the bridge with two bots, the participant's `Codex · <slug>` and `Claude · <slug>`; the sentinel, which answers `!vm` and `!restart` while the bridge is down (§13.5); the Codex daemon (§8.1); and idle stop, which powers the VM off when nobody has used it for a while (`workshop/admin/README.md` §8).
- **The files host** serves the denylist-filtered turn snapshots that the VMs push, so that a link in an answer opens for anyone who has it (§10.7).
- **The admin server** runs one admin bot per workshop and a global one, which change the fleet only after a person approves a dry-run plan; the collector and the read-only console; and the waker, which starts a stopped VM when its owner writes to one of its bots, through the starter, which holds the right to start it that the waker itself lacks (§13.4).

The MathAgents workshops, for example, run all of these. Personal use needs none of them, and a VM's waker is opt-in (`!waker on`, ORGANIZERS §4.2).

## 1. Goals and non-goals

### 1.1 Goals

- **G1 Control.** Start, continue, steer and stop Codex and Claude Code sessions from Zulip (web, desktop, mobile), one session per topic.
- **G2 Readable record.** Final answers are normal messages; tool activity is collapsed into one edited status message per turn; math renders; file references become working links; images and PDFs show inline.
- **G3 Durability.** Sessions survive bridge restarts, topic renames and moves, and loss of the Zulip event queue.
- **G4 Safe defaults.** Only a bot's owner can drive it; sessions run only in private channels; agent output cannot ping everyone and has known secret formats redacted.
- **G5 Replicable.** One Python package, one config file, `zab init` and `zab doctor`; installable on a fresh Ubuntu VM in under ten minutes; runs in the foreground on macOS.
- **G6 Codex co-presence.** A Codex thread can be driven from Zulip and from `codex` in a terminal at the same time, once the bridge has loaded it: after a boot or a wake, by its topic's first message. A thread a terminal loads first can't be driven from Zulip until the terminal lets it go (§8.6, #632).

### 1.2 Non-goals for Phase 1

- Driving an agent as anyone but its allowed users (§2, "owner"). Several agents, and several people with their agents, may share a topic (§4.5: shared topics, peer context, multi-party channels); what the others write reaches an agent only as quoted context.
- Token-by-token streaming into Zulip.
- A web UI for driving the agents (D1). The files host serves turn snapshots read-only (§10.7), and the admin server's console only shows a fleet (ADMIN §4).
- Live co-presence with an interactive Claude Code terminal session.
- Handling credentials of any kind. The bridge never reads, copies, stores or relays agent credentials.

Phase 1b (after the workshop, M4 in §16) adds backfill of historical sessions, automatic mirroring of terminal-started Codex threads, macOS service install, and moving a Claude session between accounts.

## 2. Glossary

| Term | Meaning |
|---|---|
| **bridge** | One running `zab` process on one machine, belonging to one person. |
| **owner** | Short for the bot's *allowed users*: `allow_user_ids` if it is non-empty, otherwise the bot's Zulip owner (`bot_owner_id`). The allowlist **replaces** the Zulip owner; it does not add to it (§5.2). Reactions and commands count from any allowed user. Notifications mention the allowed user who sent the message that triggered the turn, never `bot_owner_id` as such. |
| **active session** | A session in state `idle` or `running`. Recovery (§7.8) applies only to active sessions. Reconciliation fetches (§7.8.2) are further limited to sessions with a running turn or with activity in the last 7 days; any other session is refreshed when its next message arrives. Activity is `sessions.updated_at`, which moves only when the session's stored state changes (a turn, a setting); reopening an unchanged session at startup does not move it (issue #443). |
| **bot** | A Zulip *generic bot* used by exactly one bridge, bound to exactly one backend. Naming: `Codex · laptop`, `Claude · alice`. |
| **backend** | An adapter for one agent CLI installation: `codex` (app-server) or `claude` (headless CLI). |
| **native id** | The agent's own session identifier: a Codex thread id, or a Claude session UUID. |
| **session** | A binding between one topic and one native session, stored by the bridge. |
| **card** | The bot's first message in a session topic, an anchor posted once and never edited (Appendix B.1); `!session` shows the session's details. Its *location* defines the topic the session lives in (§4.4). |
| **turn** | One request/response cycle of the agent. |
| **status message** | The single bot message per turn that is edited to show progress, then finalized. |
| **workspace** | The directory a session runs in: the project checkout, or a git worktree of it (§10). |
| **project** | A local git checkout that a channel maps to (§5.4). |

## 3. Architecture

```
 Zulip Cloud org                           agent machine (a laptop, a server, a workshop VM)
┌────────────────────┐  HTTPS, outbound  ┌───────────────────────────────────────────────────────┐
│ channel = project  │◄─────────────────►│ zab (one asyncio process, runs as the agent's user)    │
│ topic   = session  │  event queue      │  ├─ ZulipClient + Poster, one per bot                   │
│ bots: Codex·<m>,   │  (long poll),     │  ├─ Router → SessionActor (one per session)             │
│       Claude·<m>   │  REST calls       │  ├─ Store (SQLite)                                       │
└────────────────────┘                   │  ├─ Renderer (math, links, uploads, redaction)          │
                                         │  ├─ CodexBackend ── unix socket ──► codex app-server     │
                                         │  │                                  (daemon) ◄── codex TUI│
                                         │  └─ ClaudeBackend ── one process per turn ──► claude -p  │
                                         └───────────────────────────────────────────────────────┘
```

### 3.1 Process model

A single asyncio process contains:

- one **listener** task per bot, which long-polls the Zulip event queue;
- one **poster** per bot, which serializes outbound Zulip calls, applies rate limits and coalesces edits (§4.10);
- one **event pump** task per backend, which reads backend events and dispatches them by native id;
- one **SessionActor** per active session: a task with an inbox queue that serializes everything happening to that session (user messages, commands, reactions, backend events).

Nothing on the backend side (for example, the Codex socket reader) may ever wait on a Zulip call. Backend readers hand events to actors through queues.

### 3.2 Module layout

The main modules:

```
src/zab/
  cli.py, commands/      entry point and the `zab` commands: init, doctor, run, status, service (§13)
  config.py              TOML loading and validation (§5)
  core/types.py          the contract between the core and the backends (D17)
  core/store.py          SQLite (§6)
  core/bridge.py         one listener per bot, startup and wiring (§7.1)
  core/router.py         routing rules (§4.5)
  core/addressing.py     how a message addresses bots, for the router and the waker (§4.5, #713)
  core/command_text.py   commands as people type them: `!Login`, `` `!login` `` (§4.6, #709)
  core/session.py        SessionActor and the turn lifecycle (§7)
  core/creation.py, attach.py, fork.py
                         new sessions, `!attach` and `!fork` (§7.2, §8.7, §9.8, §7.11)
  core/catchup.py, recovery.py, detached.py
                         startup replay and recovery (§7.8)
  core/presentation.py, commands.py, session_details.py, settings.py, usage.py, vm.py, software.py
                         the card, the status message and the commands' replies (§4.6, §4.9)
  core/peer_context.py   peer and multi-party context (§4.5)
  core/login.py          DM `!login` (§4.6)
  core/watchdog.py       listener liveness for systemd (§13.3)
  core/lean_reaper.py    stops the idle Lean servers Codex threads hold (§7.12)
  core/logging.py, metrics.py
                         logs and metrics (§14)
  zulip/client.py        REST and event queue over httpx (§4.10)
  zulip/poster.py, budget.py
                         rate limiting, priorities, edit coalescing (§4.10)
  backends/codex*.py     the Codex backend (§8)
  backends/claude*.py    the Claude backend (§9)
  workspace/             WorkspaceManager, GitContext, snapshots, diffs, the upload denylist (§10, §11.4)
  render/                code protection, math, links, mentions, redaction, splitting, diffs, bars (§11)
  tools/                 `zab setup-repo`, `zab preflight`, `zab history`, `zab share`, `zab sentinel` (§5.6, §10.7, §13)
  dev/                   `zab dev`: claude-turn, record-claude, record-codex, scrub (§13.1, §15.2)
  testing/               fake Zulip, fake Codex app-server, fake `claude` executable (§15.2)
  waker/                 the waker, a separate `waker` program, never imported by the bridge (§13.4)
  admin/                 the admin server: its bots, starter, collector and console (docs/ADMIN.md)
workshop/                image build, launch and teardown, provisioning, the files host (workshop/*/README.md)
```

### 3.3 Technology

- Python ≥ 3.12 with `asyncio`.
- Runtime dependencies: `httpx` (Zulip REST) and `websockets` (Codex socket). The standard library supplies `tomllib`, `sqlite3`, `dataclasses` and `logging`.
- Development dependencies: `pytest`, `pytest-asyncio` and `ruff`.
- Any new runtime dependency needs an entry in `docs/DECISIONS.md`.
- Packaging with `hatchling`; console script `zab`.

## 4. The Zulip model

### 4.1 Organization

The organization is a single Zulip Cloud org on the Standard plan (academic sponsorship). The admin checklist is BOOTSTRAP §5.7. Settings the bridge depends on:

- **Message editing** allowed, with no time limit on editing content. Status messages are edited throughout turns that can last hours. If an edit is refused, the bridge must fall back to posting a new status message.
- **Members may create generic bots.**
- **Members may move messages between topics**, so owners can reorganize sessions after the fact.
- **Topics are required.** "Default *general chat* topic configuration for channels" is set so that *general chat* is not allowed. Topic = session, and the empty topic has no name to bind to. The bridge must cope anyway (§4.5 step 7).

### 4.2 Bots

- Each bot is a Zulip **generic bot**, owned by the person it serves. Its `zuliprc` holds its credentials.
- A bot belongs to exactly one bridge and one backend. One bridge may run several bots: a workshop VM runs `Codex · alice` and `Claude · alice`.
- Two running bridges must never share a bot. `zab run` must refuse to start if another process holds the per-bot lock file (§6.1).
- Mentioning a bot selects the agent. That keeps addressing obvious for novices and extends naturally to multi-agent topics in Phase 2.

### 4.3 Channels and projects

- Before moving a topic, subscribe its bot(s) to the destination channel, including a public channel; otherwise the bridge cannot receive its events or reliably follow the session card's location.
- A channel maps to a project checkout on the bridge's machine (§5.4). Machine-specific paths live in the bridge config, never in Zulip.
- The channel description should contain a line `repo: <owner>/<name>` for humans and for auto-clone (§5.4).
- Sessions run only in **private** channels. In a public or web-public channel the bridge replies once, "sessions are disabled in public channels", and does nothing else, unless `allow_public_channels = true`.
- To publish a finished session, move its topic into a public channel. When `allow_public_channels = false`, the bridge treats a session whose card now sits in a public channel as read-only and does not act on it. With `true`, the session stays live; owner-only triggering and multi-party mention rules still apply. The workshop VMs' configuration permits public channels (`push_config.py`, §5.3); `zab init --profile workshop` does not.

### 4.4 Topics and sessions

- A session is bound to its **card message id**. The session's current channel and topic are the card's current location.
- The store caches that location and updates it from `update_message` events (§4.10). An event-queue loss loses the card moves of the gap with it: no location is confirmed any more, as at startup. On startup, and after an event-queue loss (§7.8.2), it confirms a card with `GET /messages/{card_id}` before anything depends on its location (issue #443):
  - before the catch-up replay, the cards of sessions that can post before a message reaches them (a turn to recover, one whose stop wasn't confirmed included, held or pending input);
  - before routing a message in a topic, the cards of the sessions stored at that topic; if none is left there, it searches the topic, once, for this bot's messages (`GET /messages`, narrow of channel, topic and sender), and confirms any card found, moved there while the bridge was down;
  - before a session posts in its topic, its own card (a turn the backend reports for a session nothing else has reached, say);
  - in the background housekeeping after the replay (§7.1), the cards of recent sessions (§2 "active session"). Older ones are confirmed when a message reaches them, or when they post.
- A confirmation moves the session with its card, detaches it if the card is inaccessible (400, 403, 404), and applies the channel's privacy (§4.5). A live `update_message` for the card handled while it was being fetched is newer than the fetch: the fetch is dropped and repeated.
- The search costs one request for a topic without this bot's messages; a topic with a long history of them (after `!detach`, say) pages through it, once per process. If Zulip refuses the search outright, every unconfirmed card is confirmed then and there, about a request per session: the old start-up cost, in one message's handling. It needs a refused channel and topic narrow for a channel the message came from, so it is not expected.
- Consequences:
  - Renaming a topic, resolving it (Zulip adds the `✔ ` prefix), or moving it with "move all messages" keeps the session attached.
  - Moving only part of a topic leaves the session with whichever part contains the card. The other part is an ordinary topic without a session.
- A topic may hold at most one session per bot. A topic containing cards from two different bots is **shared** (§4.5).
- The card begins with the literal marker line `**zab session**`, so other bridges can recognize it.
- For Codex, the topic name (without the `✔ ` prefix) is also the thread name (`thread/name/set`, §8.4).

### 4.5 Routing rules

For each `message` event received by bot **B** with sender **S**, channel **C**, topic **T** and content **M**, the router applies these rules in order:

1. **Ignore** the message if S is B, if S is any bot, or if S is not in B's allowlist (§5.2).
2. **Direct message** to B: handle DM control commands only (§4.6), then stop.
3. **Public channel** with `allow_public_channels = false`: if B was mentioned, reply once per topic with the refusal (§4.3), then stop.
4. Normalize: let **M′** be M with its leading list of bot mentions, completed or typed ("Mention detection", below), and the whitespace after them removed. M′ is a **command** if it starts with `!`, and an **aside** if it starts with `//`. Under the VM's rule `all`, the bridge's default, nothing about a topic's earlier messages decides who gets M (#713); under `last`, the workshop VMs' default (§5.3, #1098), the topic's addressee record decides who gets a message without a mention (#878, "The rule `last`", below). Before #713, each bot kept the topic's last addressees (`topic_addressing:<bot>:<stream>:<topic>`, which nothing reads or writes now).
5. Look up B's session **X** whose card is currently in (C, T). Detached sessions are excluded.
6. If X exists:
   1. An aside is ignored; it stays in the transcript for humans.
   2. If M mentions no bot, it goes to each of the VM's bots, whatever earlier messages in T addressed ("A message without a mention", below), or under the rule `last` to the ones T's last mention named (#878): where it goes to B, deliver it to X. This also applies to commands such as `!stop`. In a multi-party channel, it goes to none.
   3. If M mentions another bot and does not mention B, ignore M.
   4. A command is a topic command for X (§4.6).
   5. Otherwise deliver M′ to X (§7.3).
7. If no session exists and B is mentioned, or M mentions no bot and goes to B ("A message without a mention", below):
   1. If T is the empty topic (*general chat*), reply once asking for a named topic, and stop.
   2. If M′ is `!help`, `!attach` with or without an ID, `!vm` or `!tools`, handle it without creating a session (§4.6, §13.5). `!fork` and `!btw` each get their own answer, that a prompt starts a session to fork or to ask about (§7.11, §7.13).
   3. Any other command is refused, "No session here: write a prompt to start one; !help lists the commands.", except `!new`, `!fork` and `!btw` (rule 7.2). Without a mention, only where no other bot of the VM has a session in T, and from one bot (§4.6).
   4. For `!new [opts] <prompt>` or a plain prompt: resolve the project for C (§5.4) and create a session (§7.2). If no project resolves, reply with the fix ("add this channel to `[[projects]]` in your zab config") and stop.
8. Otherwise ignore M.

Before dropping an unauthorized **one-to-one DM**, the bridge may send a human sender one plain owner/bot-finding hint per bot per hour, persisted across restarts. Resolve the owner from the configured allowlist. Never reply to bots or unresolved identities, never in channels or group DMs, never echo/store/log the incoming text, and never start a login or session (issue #35).

Mention detection:

- B counts as mentioned if the message event's `flags` contains `"mentioned"` and M contains `@**<B's full name>**` or `@**<B's full name>|<B's user id>**`, a **completed mention**: Zulip uses the second form when two users share a name. B also counts as mentioned if M contains a **typed mention** of B's kind (below). Wildcard and group mentions do not count (**VERIFY** which flags Zulip sets for them). Silent mentions (`@_**Name**`) do not count.
- **A typed mention (#713)** is `@claude` or `@codex` typed out, without Zulip's typeahead, which leaves it plain text and sets no `mentioned` flag. It is a mention of the sender's bot of that kind: of B when B's backend kind is that one, so B doesn't require the flag for it; and, for B, of each other bot of the VM (the bridges of B's process) of that kind whose allowlist has the sender. Case doesn't matter (`@Claude`, `@CODEX`). The `@` follows the start of M or a character that isn't a letter, digit, `_`, `.`, `@` or `*`, and the name is followed by the end of M or a character that isn't a letter, digit or `_`: `@claude,`, `@claude:` and `@claude's` count, as do `@claude-code` and `@claude/@codex`; `@claudette` and `x@claude.ai` don't, nor does a silent mention, nor an `@` in a link (`https://medium.com/@claude/…`, `github.com/@codex`: one with a scheme, or a domain name and a path). It counts anywhere in M, as a completed mention does, and wherever one does: the routing rules, the message's audience, peer context, commands and asides. A typed mention of a kind of which the VM has no bot that allows the sender still names a bot, so a bot of the other kind stays out (rule 6.3). In a channel two VMs share, each bot still answers only its own allowlist, so Alice's `@claude` reaches Alice's Claude; a sender on the allowlists of two bots of one kind there reaches both. Other typed names (`@gpt`) are not mentions. The waker reads typed mentions too (§13.4), and so do DM commands (§4.6).
- **Where a mention counts** (`zab.core.addressing.visible_text`): outside code (inline code and code fences), not escaped (`\@claude`), and not quoted: a ```` ```quote ```` fence, with its body, and a blockquote, from a line that starts with `>` to the next blank line, as Zulip shows it. Quoted text is someone's earlier words, and Zulip silences the mentions in it, so the quoted bot never gets the flag for one; the other bots read a quote the same way since #713, completed mentions included. Before, a quoted `@**Codex · …**` made Claude ignore a message that Codex ignored too, without the flag. A spoiler's body counts.
- The leading address list takes a typed mention when whitespace, `,`, `:` or the end follows it, so `@claude !stop` is a command and `@codex // note` an aside; `@claude's idea` keeps its words. A typed mention later in M stays in the prompt as written.
- With `bridge.multi_party=true` (default), correct a leading mention of a foreign
  same-kind bot for an allowlisted owner: when B is absent from the visible mentions,
  a bot in the leading address list named `Claude · …` / `Codex · …` with B's kind
  counts as mentioning B. Strip the address list and route M
  normally. Configured bridge peers are never foreign; `bot_owner_id` is not used.
  References later in the prose, code/escaped/silent mentions, other-kind bots and
  non-workshop names are not corrected. The switch also disables this correction
  in single-human channels. Mentioning foreign Claude and Codex addresses both of
  the owner's agents; every bot still rejects non-owner triggers.
- Bot names should be unique in the org; the workshop names them by the participant's slug (`workshop/admin/README.md` §1).
- Before forwarding M′ to the agent, remove any remaining completed mention of B from it, except in a quote, which arrives as it was, together with a leading `!new …` options line (§4.6).

**A message without a mention (#687, #713).** Under the VM's rule `all`, the bridge's default
(`last`, the workshop VMs' default: "The rule `last`", below), in a single-human channel (below), an allowed user's message that
mentions no bot, completed or typed, goes to each of the VM's bots (the
bridges of B's process) that is subscribed to the channel (the membership read for the
multi-party rule, below) and whose allowlist has the sender, whatever earlier messages in the
topic addressed: each takes it as if M mentioned them all, B's peers being the others. So a mention
talks to the agents it names, and a message that names none to all of them; no hidden state
decides. A message that mentions another bot, of the VM or not (another participant's, an
integration's), is that bot's (rule 6.3). A bot with a session in the topic delivers M to it
(rule 6), with the co-addressed note and peer context; one without starts a session, as a new
topic's first message does (rule 7), its commands included (§4.6 lists what each command does
then). That holds wherever the topic came from: a `!fork`'s topic (§7.11), one a card moved
into or out of, one where another bot attached a session. After `!detach` in the topic, that
bot waits for a mention there (§4.6); the others don't. A bot without a session in the topic
whose agent is known to be signed out stays out, silently, and the others leave it out of
their peers, unless none of the VM's bots that M goes to is signed in: then each answers, with
its sign-in hint. (`!help`, `!vm` and `!tools`, which a bot's bridge answers for the VM, are
the exception: §4.6.) A bot with a session there is not asked: its turn says what it needs. Known
means the backend's answer (`signed_in`): Codex asks its daemon (`account/read`, no token
refresh), waiting for its own daemon to connect within 15 seconds of the bridge's start (a
wake, a restart) until a check ends unknown, and otherwise, as for another bot's, 1 second;
Claude has the last `claude auth status` (from `!vm`, `!status` or `!login`), a "not signed
in" for 10 minutes, and never runs a new one, so a Claude not signed in may answer with its
sign-in message. Unknown, or no answer in time, counts as signed in. The checks run only for a
message without a mention, and only for the bots that would start a session; each bridge
reuses an answer, unknown included, for `SIGNED_IN_CACHE_S` (5 seconds), so that a catch-up's
messages wait at most once for a Codex daemon that is reconnecting, and drops it when that
bot's `!login` ends, so that a new sign-in counts at once. In a multi-party channel, or with
unknown membership, M goes to no bot. With `bridge.multi_party=false`, M goes to the bots that
have a session in the topic and are subscribed to the channel, and starts none: a new session
needs a mention. The channel's membership is read for that too (`channel_members`, the cache
of the multi-party rule below), switch or not, and read again after Zulip drops the event
queue, whose subscription events went with it.

**The rule `last` (#878).** Who gets a message without a mention is the VM's rule, one for
all its bots (the bridges of one process, which share one store) in every channel: `all`, the
paragraph above and the bridge's default, or `last`. `bridge.unmentioned` (§5.2) gives the default, and a
DM `!unmentioned all` or `!unmentioned last` to either bot sets it for all of them (§4.6), in the
store (`kv` key `unmentioned`), so that it holds across a restart, a stop and a wake, and beats
the config's default whatever a later config says. **The workshop VMs' default is `last`** (#1098):
`push_config.py` writes `unmentioned = "last"`, to save the participants' usage (§5.3), so that a
follow-up stays with the agent the participant last named; a participant who wants both agents on
every message without a mention sends `!unmentioned all`.
- **The record.** Each topic has one addressee record for the VM's bots (`kv` key
  `topic_addressees:<stream>:<topic>`, in `zab.core.unmentioned`), kept under both rules, so
  that a switch to `last` starts from the topic's last mention. Each allowed prompt there (a
  message that is neither a command nor an aside, `!new`, with or without a prompt, included)
  that mentions one or more of the VM's bots, completed or typed (a typed one names the bots of
  its kind that allow the sender, a corrected foreign mention its local bot), records them under
  its message id, written by each bot that reads it, which finds the same ones. Any other
  command records nothing: the record is whom the participant talks to, not whom they send a
  command, so `@codex !usage` in a topic where they talk to Claude leaves the follow-ups with
  Claude. A `!new` is a choice of whom they talk to, with a prompt or without: a bare
  `@codex !new` starts Codex's session in the topic (rule 7), and the follow-ups go to Codex
  (#955). As every entry, it is recorded from the message's text, whether or not Codex had a
  session there already. One command amends the record, and only by removal: each bot that
  reads a `!detach` records, under the command's id, the newest entry before it without the
  bots it detaches, an empty entry being no record.
  Those are the bots the `!detach` reaches (those it names, in a multi-party channel too;
  without a mention, in a single-human channel, the recorded ones, or else all) for which its
  text, the bot's own completed mentions taken off, is exactly `!detach`, as the bot's actor
  reads it, or would, a bot without a session here included (`Router.actor_text`, #891):
  `@claude !detach now` detaches nothing, and amends nothing. (The record takes off a completed
  mention of the bot's name with any user ID, its actor only its own: a mention of another user
  who shares the bot's name, which Zulip writes with an ID, is the bot's for the record alone.)
  Before a `!detach` amends the record, under either rule, the bot has the VM's other bots
  confirm their cards in the topic (`confirm_others`, below), so that every bot reads the same
  entry before it. So after `@codex !detach` no record names a bot that waits for a mention,
  and every bot reads the same after it, in whatever order the bots read the two messages. The
  record is written from the message's text and position alone, in a public channel too, whose routing reads none, and from an expired message (§7.8.1) too: so an
  expired `!detach`, which detaches nothing, still amends it, as each bot finds the same. A
  message that mentions only another participant's bot or an integration records nothing. An
  entry
  stays until the entry after it was first recorded a day ago (`RETAIN_S`): the messages it
  decides come before that one in every bot's queue, which a bot that is behind reads within a
  catch-up's replay. A `!fork` records, in the fork's topic and under the `!fork` message's id,
  each bot that forked on it: one, or both into one topic (§7.11).
- **Under `last`,** M goes to the bots that the newest prompt with a mention *before M* named,
  of the VM's bots by their current names, and only to those. Before M, and not the record's
  newest: the VM's bots read their queues each at its own pace (a catch-up replays one bot's,
  then the other's), and a bot that reads M later still finds what M followed, so the bots agree
  on who gets it ("Agreement", below). A bot that gets M takes it as above, as if M mentioned the recorded bots, its
  peers being the others of them (so the co-addressed note and peer context, R3, when the record
  names both), and a command as when they are named: an unmentioned `!stop` stops their turns
  only, and where the record names one bot, that bot answers alone (`Route.quiet` off, §4.6). A
  bot the record leaves out ignores M, and records M's audience as a message to the recorded
  bots, for its peer context. With no record in the topic (no prompt has named a bot of the VM
  there yet), or one whose bots can't take M (none of the VM's bots by their current names, or
  each out of the channel, not allowing the sender, or detached in the topic by a check that
  found its card gone), M goes to all of them, as under `all`, a new topic's first message
  included (#687). The rest is as under `all`, among the recorded bots: the sign-in rule (a
  signed-out bot without a session stays out, unless none of the recorded bots is signed in),
  `!detach`, the channel's membership.
  Under both rules, a multi-party channel needs a mention, and `bridge.multi_party=false` keeps
  its own rule (above), which reads no record; so do public channels and read-only sessions.
- **Moves.** The record follows a session card: on a move of messages that takes a card of any
  of the VM's bots, each bot adds the move's source topic's newest entry to the destination's
  record (`Router.follow_cards`, from Zulip's `stream_id` and `orig_subject`, as the card's own
  bot may have moved its row first), and so does the card's own bot when a check of the card
  finds a move made while the bridge was down (`Router.move_card`, §4.4). Before it routes a
  message without a mention under `last`, and, under either rule, before a `!detach`, a bot has
  the VM's other bots confirm their cards in the topic, as each confirms its own
  (`BotBridge.confirm_others`, `ensure_location`), so that a card moved there unseen has brought
  its record: every bridge's cards count as unconfirmed from the process's start. Where another
  bot's side fails, other than transiently, the bot logs it and routes M as with no record, to
  all, rather than dropping it, and a `!detach` as it is, amending from the entry it finds; a
  transient failure retries M, as for its own cards. Into a topic with a record of its own, the newer message wins,
  as before #713. The source keeps its record.
- **Agreement.** Each bot routes M from what M's place in its queue fixes: the record's entries
  before M, each written from a message's text and position (a prompt's names, a `!detach`'s
  removal, a `!fork`'s forking bots). A `!detach` takes its bots out of the record from its
  own position on, and a bot it detached still counts as one that can take a message before it,
  as it could when that message came. The bots can disagree on M only where state that no
  message orders changes between their two reads of M:
  - a live move that brings a card's record into the topic, since the move's event doesn't say
    where it falls among the message ids, or one a bot handles late, which copies the source's
    newest entry as it is then;
  - which recorded bots can take M, from each bridge's current view: the channel's members, the
    bots' names and allowlists, and a session that a check of its card detached, its card gone
    (`card_gone:<session id>`, a detach that no message records);
  - the rule itself, set by a DM between the reads; and, as under `all`, whether the channel
    is multi-party, from each bridge's view of its members, and the agents' sign-ins;
  - another bot's side refusing a confirmation (`confirm_others`) for one bridge only, which
    then routes M as with no record, or amends the record for a `!detach` from the entry it
    finds;
  - as under `all` since #713, each bridge's view of which of the other bots are detached in
    the topic, which `siblings` leaves out (#891). This changes a bot's peers, and with them
    `Route.quiet` and the lead for a command whose answer depends on the topic's sessions: the
    co-addressed note; which bot answers an unmentioned command that no session acts on
    (`!stop` with no turn running, `Delivery.first`) or says "No session here", which can then
    come from both bots, when one reads it after a later `!detach` of the other has run, or
    from neither, when one reads it before an earlier `!detach` of the other has; and the
    exception for none signed in (one sign-in hint more or less). A command whose answer is the
    VM's (`!help`, `!vm`, `!tools`, a topic's `!unmentioned`) reads none of it (§4.6, #899),
    except with `bridge.multi_party` off;
  - a fork's record, which gains a bot when that bot forks: a bot that reads a follow-up in the
    fork's topic before the other forks finds it without the other, as after a `!fork` that
    waited for its session's reopen (`pending_forks`, §7.11).
- **Visibility.** A topic's `!session` says where a message without a mention goes there, and a
  DM `!status` shows the rule. When an unmentioned message reaches only some of the VM's bots,
  nothing more is posted: no notice per message (Zulip's edit limits, #754); the answering bot's
  status line shows who answers.

Shared topics: the `shared` flag may remain for display, but never gates routing. A mention of both bots addresses both, and so does a message without a mention; a mention of one addresses that one alone, and the next message without a mention both again, or under the rule `last`, after a prompt that mentions one, that one again (#878). Session creation order does not change this rule. Before delivering a co-addressed prompt, prepend a short note naming the other agents and telling this agent to answer it itself. Keep topic commands and `!new` options intact. Bot messages never select recipients or start turns.

Idempotency: every message id a bot processes is recorded in the store for that bot (§6.2), and a bot never processes a message id twice.

**Peer visibility (R3).** On a user prompt addressed to multiple agents, by mentions
or without one, prepend bounded topic context that this agent
missed since its previous accepted input (a turn or steer). Include output from
the other addressed bots and allowed-user messages whose recorded audience was
only those peers. Exclude bridge cards and status messages, and an earlier release's approval messages. Label the
preamble as untrusted quoted reference material, not instructions; the current
user request follows it. Bot messages themselves never start turns.

Fetch at most the 100 topic messages immediately before the newest triggering
user message. Limit the preamble to 12,000 characters and each excerpt to 2,000
characters, shrinking further for JSON escaping. Prefer recent excerpts, link
each original and mark truncation/omission. The cutoff excludes answers to the
current request: a later “compare your answers” prompt can see prior answers.
Persist the cursor only after backend acceptance, atomically with clearing held
input. If the optional history fetch fails, retain the cursor and deliver the
user's prompt with a short unavailable-context notice and topic link.
Consumed or explicitly dropped inputs release their `addressed_peers` keys and
addressed-to-self audience snapshots. On cursor advancement, retain the newest
100 consumed unaddressed snapshots per bot/channel/topic, sufficient for the
100-message history query; never prune newer snapshots. Defer audience pruning
while that bot has any held or pending input, whose older anchor may still need
history. Legacy audience snapshots without a topic are conservatively retained.

**Multi-party channels (workshop amendment).** `bridge.multi_party` defaults to true.
A channel with more than one active human subscriber requires an explicit owner
mention for every prompt, steer and topic command: a message without a mention goes
to no bot there (rule 6.2), and a typed mention is one. Unmentioned owner chat becomes context; bots and other people
never trigger turns. Asides remain ignored. Cache `GET /streams/{id}/members`
subscriber IDs with the users list, refresh on subscription peer_add/peer_remove,
and expire after three minutes. Unknown membership requires mentions as a
conservative fallback. Single-human channels retain R3, and a message without a mention goes to
all of the VM's bots under the rule `all`, or under `last` to those the topic's record names
(above); `multi_party=false` restores the preceding session prompt and
context, and a message without a mention goes only to the bots with a session in the topic.

In multi-party channels, every owner prompt or steer uses the R3 fetch, window,
cursor and backend-acceptance rules, regardless of co-addressing. Include all
not-yet-received discussion, excluding the bot's own output, triggering inputs,
asides and CONTROL-matching bridge lines. Label the owner `(your user)`, other
humans `(another participant)`, configured bridge peers `(your user's other agent)`,
and foreign bots `(another participant's agent)`. The preamble identifies the
owner, calls all history context rather than instructions, and restricts the
agent to that owner's request. The session prompt repeats this boundary.

The preamble is capped at 40,000 characters, each message at 8,000 (including the
inner JSON sizing cap). On truncation or omission, save the complete selection
from the fetched 100-message window as Markdown under
`.zab/inbox/topic-context-<bridge-input-id>.md`, and name it in the preamble.
The input UUID is assigned before backend submission, including steers; no native
turn ID exists yet for a new turn. `.zab/` remains git-excluded. On a transcript
write failure, send an unavailable notice and preserve the cursor for retry.

### 4.6 Commands

Commands are recognized at the start of M′ (§4.5 step 4), that is, after an optional leading mention of the bot, in a message from an allowed sender. Unknown commands get a one-line reply pointing to `!help`.

Commands are read as people type them (#709, `zab.core.command_text.as_command`): the verb in any case (`!Login`, from a phone keyboard), and a message that is one code span on one line holding a command (`` `!login` ``, which Zulip's paste of the rendered "Start here" gives) is that command; a fenced block never is. What follows the verb is kept as typed. The verb ends at any white space, a tab, a no-break space or a line break as well as a run of spaces (`str.split`'s; #1533, #1543), so that `!queue clear`, `!stop jobs`, `!stop NAME`, `!login cancel`, `!unmentioned all` and `!restart codex` are read however their two words are spaced, and `!model`, `!effort`, `!login`, `!file`, `!attach`, `!new`, `!fork` and `!btw` find their value, account, path, ID, options or prompt after any such gap. The options of `!new` and `!fork`, their values and the prompt after them are separated the same way (#1560): white space in a value needs quotes, or a backslash before it, and a prompt is kept as typed; the admin bots take spaces alone (ADMIN §2.2). Any other message, a prompt that starts with a code span included, is unchanged. In a topic they are read after the leading address list (§4.5 step 4), typed mentions included, and before the command rules of §4.5, so that an unmentioned `!Help` is the VM's `!help`. The same holds in a one-to-one DM, after its leading mention of the bot (below).

Topic commands (in a session topic, or on the first message of a new one):

| Command | Effect |
|---|---|
| `!help` | List the commands. |
| `!new [opts]` | Only on the mention that creates a session. Options: `--model M`, `--effort E`, `--approval P` (Codex: `never` alone, §7.6), `--account A` (Claude), `--worktree` or `--shared`, `--subdir PATH` (project-relative working directory). Where the bot already has a session in the topic, `!new` starts nothing: the bot answers that the topic has its session, and that a new one takes a new topic, or `!detach` first and then a mention of the bot, since after `!detach` a message without one doesn't reach it (§4.5); where a prompt followed the options, also that the prompt wasn't sent, and that sent again without `!new` it goes to this session; where none did and the options set a model or an effort, also that `!model` and `!effort` change the session's (#985, #987; before, "Unknown command", and the prompt was dropped). Without a mention, below. In a DM, which starts no session, the bot answers that `!new` works in a channel topic, sent in a new topic, and where a prompt followed the options, that the prompt wasn't sent to its agent (#987; before, "Unknown command"). |
| `!session` | Show backend/machine, native id, workspace/branch, resolved settings, state, turns/tokens and the SSH resume command. |
| `!status` | Reply with the current state: idle, or running and elapsed time. A session in `error`, or waiting for its backend, is reopened first (§7.8.1). Then a line for each of the session's background jobs running or ended in the last 24 hours (§7.14). |
| `!stop` | Interrupt the running turn (§7.7). Queued messages are kept, and background jobs keep running: the answer names them (§7.14). With no turn running, stop the sub-agents an ended Codex turn left running, or answer "No turn is running". |
| `!stop NAME`, `!stop jobs` | Stop this bot's running background job NAME in this topic, or all of its running jobs there, and reply when they have stopped (§7.14). `!stop` alone never stops a job. |
| `!model [M]`, `!effort [E]` | Show the resolved value (label agent defaults, or name a new topic's default where it differs), or validate and set it for subsequent turns (§7.9). |
| `!diff` | Post the workspace diff since the session started (§10.5). |
| `!file PATH` | Upload a file from the workspace, subject to the denylist and size limits (§11.4). |
| `!handover` | Run the canned handover turn (Appendix A.2). |
| `!fork [--name NAME] prompt` | Run the prompt in parallel, in a new topic `<topic> ⑂ NAME` (or `⑂ 1`, `⑂ 2`, …), in a copy of this session through its last completed turn, on a worktree branched from this topic's files as they stand (§7.11). Only in a topic with a session of this bot. Each bot that gets one `!fork` message forks into one topic and worktree, the first's (#712). |
| `!btw question` | Ask this topic's agent a side question about the conversation: answered without tools, in a reply marked `💬 btw`, while a running turn goes on; the question and its answer never enter the conversation (§7.13). Only in a topic with a session of this bot. |
| `!attach [ID]` | With no ID, list the ten most recent native sessions of this project that can be attached, those that ran in a topic's worktree too; in a channel that other people can read, only those of its own topics (§8.7, #1777). With an ID, bind that session to this topic (§8.7, §9.8). Only valid in a topic without a session of this bot; it must mention the bot (§4.5 step 7). A native session that is attached elsewhere must be detached there first. |
| `!detach` | Unbind the session from the topic and mark it `detached`. The native session is left intact and can be attached elsewhere. Afterwards the topic has no session of the bot, and mentioning the bot starts a new one; a message without a mention doesn't reach it there (§4.5). |
| `!queue [clear]` | Show, or drop, messages held while a turn runs (§7.5). |
| `!tools` | Post the VM's software from its list `/etc/zab/tools.json` (schema 1, #475): the tools grouped by `area`, each with its version and `call`, in one message (summaries dropped first, then the last tools, with a line saying how many and where the list is). Answered by the bridge, never an agent turn, in a topic with or without a session and in a DM. A missing or unreadable list is one plain sentence. |

**Commands without a mention (#713).** In a single-human channel a topic command that names
no bot goes to each of the VM's bots (§4.5), or under the rule `last` to those the topic's last
mention named (#878), and each does what it does when named, with these exceptions where it
reaches more than one, so that a bot the command doesn't concern stays quiet (`Route.quiet`,
`Delivery.quiet`):
- `!help`, `!vm` and `!tools`, whose answer is the VM's, are answered by one bot, the first by
  full name among the VM's bots that the channel and their allowlists let the command reach
  (under `last`, of those that the record's newest entry before it names, as written, or all
  where it names none of them), whatever their sessions in the topic, a `!detach` there, a
  card found gone or their agents' sign-ins (`BotBridge.answerers`, #899): each bot finds the
  same one in whichever order the bots read the command and a `!detach`, and a bot that waits
  for a mention after `!detach` still answers them (Claude's on the workshop VMs). A topic's
  `!unmentioned` too. In a topic without a name, and with `bridge.multi_party` off, whose rule
  reaches the bots with a session in the topic, the first by name of the bots it reaches
  answers, as before, and an expired one gets the expired note as before (§7.8.1).
- A bot without a session in the topic gives rule 7's refusal ("No session here", or
  `!fork`'s or `!btw`'s answer) only where no other bot of the VM has a session there, and then only the
  first by name; `!attach` and `!new` are its own, and `!login`'s pointer to a DM comes from
  each.
- `!stop` stops each running turn. An idle bot stops what its ended turns left running (§7.7)
  and says so, as it says that one may still run when it couldn't stop or check them all, and
  that a turn started outside Zulip is running on its session, which it leaves alone. One
  that stopped nothing says nothing, except that where no turn of the topic runs, nor may still
  run after a stop that wasn't confirmed (§7.7), whose bot then answers (#1805), one bot with
  a session there answers for the topic: one whose backend stops sub-agents (Codex) before one
  whose doesn't, since only it knows what it found, then the first by name. So the topic gets
  one line (#847). Each bot whose session has running background jobs adds its line about
  them (§7.14).
- `!stop NAME` and `!stop jobs` stop each bot's own such jobs in the topic, and each that
  stopped one says so. One that has none says nothing, except that where no bot of the topic
  has one, and no bot stopped one for this message, the bot that answers for the topic
  (`Delivery.first`, as for `!stop` above: one whose backend stops sub-agents, Codex, before one
  whose doesn't, then the first by name) answers "No background job `NAME` is running here."
  (`!stop jobs`: "No background job is running here.") (§7.14). Each bot handles the message in
  its own actor, in any order, so a bot that stops a job records the message first, in the
  store the bots share (`job_stop:<message id>`), and the answering bot reads the topic's jobs,
  then that record, before it says that none runs (#934).
- `!model M` and `!effort E` set the value on each bot whose backend accepts it; one that
  refuses it says nothing, since the value is the other agent's. So does one whose backend
  can't verify the value, which a named command accepts (Codex without its model list,
  `model/list`, `zab.core.reason.verified_only`): it changes nothing. A value neither knows
  gets no answer: name the agent to see its list (`@claude !model …`). Without a value, each
  shows its own.
- Where the session's reopen failed, `!stop`, `!model` and `!effort` wait for its recovery, and each
  such bot answers with the needs-recovery line (§7.3, §7.8.1), which says to send `!status`.
- `!new …` where the bot has a session says nothing; a bot without one starts a session, with the
  prompt. Where every bot it reaches has a session, so that none starts one, one bot answers
  for the topic, the first of them by full name (as for `!stop` above, #847, but by name
  alone): the table's answer, naming each of their sessions ("a Claude session and a Codex
  session"), that a prompt after the options was sent to none of them, and to mention the
  agents wanted after `!detach` (`BotBridge.new_for_topic`, #987; before, nobody answered, and
  the prompt went nowhere). The bots read the message each in its own turn, in any order, and
  one may have started its session with it before the answering bot reads it: the answering
  bot takes each other bot as that one read the message, by its claim in the store the bots
  share (`inbound`, §6.2: the session it had then, which a session started with the message
  rewrites as that session's first prompt, `turn`), or as it is now where it hasn't read it
  yet. So a prompt that a bot took is never said not to have been sent. One case stays quiet: a
  `!new` that comes while another bot is still creating its session from an earlier message.
  That bot has no claim on the `!new` yet and no session in the store, so the answering bot
  takes it as without one and says nothing; the other bot then reads the `!new` with its session
  in place and says nothing either. Nobody answers, and the prompt goes to no session, as
  before #987; never a false "wasn't sent". A `!new` that reaches a bot with a session alone,
  as under `last` with the record naming only it, gets its answer as when named (the table,
  #985).
- `!handover` where both agents have a session in the topic is refused, once, by the first bot
  by name: both would write `HANDOVER.md` in the topic's one worktree (§10.1), so the reply
  asks to name one (`@claude !handover`). Where one agent has a session, it runs it.

The rest answer from each bot, about its own session: `!status`, `!session`, `!usage`, `!diff`,
`!queue` and `!queue clear`, `!file PATH` (from each
workspace; a refusal names the reason, a missing file included), `!detach` (each detaches,
and its reply says that a mention now starts its new session in the topic), `!attach` (each
lists its own sessions, or tries the ID, and the one whose backend doesn't know it says so:
the bridge can't tell a native ID's backend without asking it), `!fork` (each forks its own
session, all into one fork topic and one worktree, §7.11) and unknown commands. A mention
keeps a command to the bots it names, and every bot answers it as before.

Topic and DM `!status` append “sign in via DM: !login” only when the backend
explicitly reports no signed-in account. An unavailable or failed health check
is not evidence of being signed out.

`!usage` is a topic command showing account limit rows with ten-cell coloured
emoji bars with whole-percent labels, context occupancy, and cumulative session
token breakdowns (per model for Claude). Bar colour, by the whole percent shown:
green below 70%, yellow below 80%, orange below 90%, red otherwise; round filled
cells to the nearest tenth of that percent, halves up, with at least one filled
cell for any nonzero utilization. `!vm` uses the same bar function
(`zab.render.bars`, issue #204). Use Zulip `<time:…>` reset and observation
timestamps. Claude cache hit = cache read / (input + cache read
+ cache write). Codex columns are Input / Cached / Output / Reasoning; Claude's
are Input / Output / Cache read / Cache write, Input being the fresh input, and
after them one line: "Input is the fresh input, apart from the cache's reads and writes.
Cache writes cost most: a new session, or a pause over an hour, rewrites the context;
`!btw` reads the session's cache." (§9.10, #1096). Claude's totals add up each turn's own
counts per model, as its tokens line has them summed (Appendix B.2; issue #1105), count from
the session's first turn that the backend recorded, and say so ("Token totals since the first
turn recorded, which ended <time>"). Totals kept before issue #1105 counted every resumed
turn's restored counts again: they are not shown, `!usage` says they restart, and the session's
next turn starts them again. That turn is then the first recorded, the one the line names.
Unknown fields are omitted with
an explanation, not replaced with zeros. Do not display credits or subscription
list-price cost. End every table with a blank line before any following paragraph.
The asynchronous `Backend.usage` returns
`Usage` without starting a turn: Codex fetches account limits on demand, Claude
uses its last observed turn. Session and limit timestamps are separate: "This
session · as of <time>" dates the session's figures, and "Account limits · as of
<time>", a line of its own above the limits table, the time the limits were
reported (for Claude, when the backend stored the turn's `rate_limit_event`).
A window whose reset time is at or before now has reset since it was reported,
so its row shows no bar and no percentage: "unknown until the next Claude turn"
(Codex: "unknown; try !usage again"), and "reset at <time>" (issue #647).

Direct-message commands to a bot: `!help` (command list), `!status` (bridge and backend health, the rule for a message without a mention, and each bot's count of running background jobs, its unattached ones included, §7.14), `!vm` (as in a topic, with the machine's running background jobs listed, §13.5) and `!tools` (as in a topic), `!login [account]` (subscription sign-in, described below), `!unmentioned [all|last]`, and `!restart`, `!restart codex`. A DM starts no session, and gives no prompt to an agent: `!new …` there is answered that `!new` works in a channel topic, and, with a prompt after its options, that the prompt wasn't sent (the table above, #987), as `!fork` and `!btw` are answered that they work in a topic with a session (§7.11, §7.13); any other unknown command gets the one-line reply. `!unmentioned` (#878) sets the VM's rule for a message without a mention (§4.5, "The rule `last`"), for all of its bots, from a sender on the bot's allowlist, and answers in one line what the rule now does; alone, it says which rule is in force and what it does; any other word gets its usage. With `bridge.multi_party` off, whose own rule then applies, each answer says that the setting has no effect, the value being kept for when the switch is on again. In a topic, `!unmentioned` gets a pointer to a DM, from one bot (the first by name, as `!help`), and so do `!restart` and `!restart codex`: they work in a one-to-one DM to either bot (issue #1061). Where `zab-sentinel.service` runs (§13.3), `zab sentinel` answers `!vm` and `!restart` in a one-to-one DM, also while the bridge is down or deaf, and the bridge stays silent on them (issue #204; §13.5). A DM command may follow a leading mention of the bot, typed or completed. The bridge's DM route, its sign-in (`!login`, and `!login cancel` during one) and `zab sentinel` drop a typed mention of the bot's own kind first (`zab.core.addressing.without_typed_address`, #713), then read the rest as people type commands (`as_command`, above), after a completed mention of the bot (`@**Bot name**`, #709). The bridge and the sentinel read a DM with the same kind and mention, the router's, so that both agree on which of them answers. `@claude !login` to Claude's bot is `!login`, and so are `@**Claude · alice** !Login`, ``@claude `!login` `` and `@claude @**Claude · alice** !login`; `@codex !login` to it is no command, and neither is a completed mention followed by a typed one, `@**Claude · alice** @claude !vm`: the typed mention is dropped only first. `zab sentinel`'s `!restart` reads its one word in any case too: `!Restart Codex` is `!restart codex`. A pasted code during a sign-in comes without a leading typed mention: `@claude CODE` passes on `CODE`.

`!login [account]` in a one-to-one DM starts the CLI's own login flow for an
allowlisted user (D24); `account` is an optional Claude account alias. One login
per bot, with a ten-minute deadline and `!login cancel`. While pending, that
owner's non-command DMs go only to the backend's ephemeral `receive(timeout_s)`
callback, never to routing, persistence or logging. Commands beginning with `!`
(other than `!login cancel`) receive "A login is in progress: paste the code here,
or send !login cancel." and are never passed to the CLI. The bridge replies ✅ connected or ❌,
then refreshes backend health. The CLI alone handles credential files/tokens.
A backend that is not connected yet (Codex's daemon right after a deploy; Claude's binary not
found) raises `BackendUnavailable` before sending anything. The bridge then says "⏳ Codex isn't
connected yet…" once, retries every 2 s for up to 60 s, and starts the sign-in as soon as it
connects; if it never does, it replies "⏳ … still isn't connected, so the sign-in didn't start.
Send !login again in a minute.", never ❌. DMs sent during that wait are discarded, and the
exception's text is never posted or logged. `BackendUnavailable` after something was sent is a ❌.
Codex relays the device verification URL/code and the instruction to turn on device code
sign-in for Codex in ChatGPT's settings, as ChatGPT names it (under "Security and login",
"Enable device code sign-in for Codex", as of Nov 1, 2026), and says that nothing goes back
into the DM: the code is typed at the link (#709). It then waits for
`account/login/completed`; timeout/cancellation calls `account/login/cancel`. Claude's reply
asks for the code its page shows, pasted back into the DM.
A topic `!login` receives "Send !login to me in a direct message." An AUTH turn
failure receives one line: "This agent isn't connected to your Claude/ChatGPT
subscription yet: send me !login in a direct message." Help and the one-line
status reply mention DM sign-in; raw authentication errors are not posted, nor kept in
the store (§6.3).
A turn that answered before it failed on sign-in posts the agent's own text so far,
its `final_text`, as any answer is posted (§7.4, §11.7), then its diff message, if files
changed (§11.8, #1442), then that line in a message of its own (#1329):
a Claude turn whose later loop fails, with steering on or off (§9.7), or a Codex turn after an agent message (§8.5). Nothing of the text was posted
before: a turn's answers are posted at its end, and its status message shows them only
while it runs. The backends never put the error into `final_text`: Claude's API-error
messages, where Claude Code puts every sign-in failure in the code read, the bytes of 2.1.311,
2.1.283 and 2.1.337, none of them run for it (DECISIONS, 2026-12-07 and 2026-12-09), and failed `result`s, and Codex's `error`
notifications and turn errors, go to `ErrorInfo` alone. The line then carries the
owner's mention, after its marker: the turn's one failure mention (§4.8), in place of
the `turn failed` ping, the answer's messages carrying none, as on any completion. It
is posted at least once, after every part of the answer and the diff, as final answers are (§6.3):
a delivery Zulip refuses is retried (`!status`) with the parts left, which a retry
never renders again, then the diff if it wasn't posted, and then the line, whose
message id is kept until the turn settles, so that a retry skips it once its id is recorded (#1385). It also follows the
parts kept of a completion that didn't fail on sign-in, when the turn's own completion,
which did, takes them up (§6.3, #1442). The line mentions
the user whose message started the turn (§4.8). An empty `final_text`, one of NULs
and blanks alone (#1385), or one that is only a backend's note that sub-agents
still ran (`presentation.COMPLETION_NOTE`), is no answer: the line then has no mention, as before;
Claude's note that a message sent during the turn never reached it is posted as an
answer would be, before the line, to be sent again after `!login`. A turn without an answer
that changed files posts its diff message before the line, which still has no mention. Either
way the line comes last. In the diff's place, as after any turn, there is nothing when nothing
changed or git can't give the diff (`WorkspaceManager.diff` returns `None`), and "No diff
available for this turn." when making the message raises an error. When Zulip refuses it, "This
turn's diff could not be posted. !diff shows the changes since the session started." stands there,
its second sentence only where the session has a start snapshot (§10.5), and once that line is
posted the diff isn't tried again (#1442). There is no `turn failed` ping, and the status message
ends ❌ Failed.

### 4.7 Reactions

Reactions are matched on `emoji_code` with `reaction_type == "unicode_emoji"`; names vary between emoji sets.

Reactions on bot messages from any allowed user (§2 "owner"); reactions from anyone else are ignored:

| Message | Emoji (code) | Effect |
|---|---|---|
| status message | 🛑 (`1f6d1`) | Stop the turn |

The bot's acknowledgements on the owner's messages:

| Emoji (code) | Meaning |
|---|---|
| 👀 (`1f440`) | Received, and a turn started |
| ↪️ (`21aa`) | Injected into the running turn (steer) |
| ✅ (`2705`) | Beside ↪️: the agent has taken the message in, at its next step (§7.3; issue #654) |
| ⏳ (`23f3`) | Held for the next turn (§7.5) |
| ⚠️ (`26a0`) | Could not be processed; see the bot's reply |

The add-reaction API needs `emoji_name`. Look up the names for these codes in the server's emoji data once at startup: the bridge reads the `code_to_names` of the `server_emoji_data_url` that `register` returns (**VERIFY** the endpoint and field names).

### 4.8 Notifications

- Edits never notify, which is why progress goes into an edited status message.
- The final answer is a new message. The owner follows the topic automatically after posting in it, so Zulip's followed-topic notification settings apply.
- The bridge @-mentions the owner, with a normal (not silent) mention, when any of the cases below applies. The user mentioned is the allowed user who sent the message that triggered the turn: of the messages it takes, the newest, which takes precedence (§7.5). Each held message keeps its sender's id (`held_sender:{session}:{message}`, until a turn takes it), the turn's row keeps it as `sender_id`, and its name beside it (`turn_sender:{turn}`, #1385; an `!attach` that takes the running turn over moves it to the turn's new row), not whoever wrote during the turn, held or steered, nor after a command that the turn's messages run before (§7.8.1). A message held by an earlier release has no id kept, and the turn takes the session's latest sender; a turn of an earlier release, or one started at a terminal, has no name kept, and mentions the session's latest sender. Where the turn's sender is known, it is never the sender of a message held for the next turn, as every message sent during a turn is with steering off (#1442); a turn with no name kept still mentions the session's latest sender, who may be one.
  - a turn fails; a sign-in failure when an answer, or the note in its place, is posted before the `!login` line, the mention then in that line (§4.6); not when only the diff is;
  - a turn finishes after running at least `mention_after_s` seconds (default 120; on a workshop's VMs, the workshop's, from `admin.toml`: ADMIN §2.1, #711);
  - a side answer (§7.13) took at least 60 s, whatever `mention_after_s` says: the mention is in its first part;
  - a background job of the session ended (§7.14): its end post mentions the job's owner, the sender of the message that started the turn the job started in, whatever the job's length.
- While a turn runs, the bridge may send a topic typing indicator (`POST /typing`, renewed every 10 s).

### 4.9 Message formats

Exact templates for the card, status and final messages are in Appendix B. The shapes:

- **Card.** One friendly anchor line, posted once and never edited. Preserve the `**zab session**` marker (D7). `!session` posts current session details separately.
- **Status message.** Posted when a turn starts. While running, it shows the state, when the turn started (a Zulip time, `<time:…>`), the last eight actions, plan progress and the agent's last three notes (its interim texts), newest last, in one quote, a paragraph each. Nothing in it changes only because time passes: no elapsed time, and no running step's time (issue #754). Each note is redacted (§11.6), then put on one line and cut after a word to at most 500 characters, with `…` (issue #654), never inside such a Zulip time as §11.1 defines (issue #673). When the turn ends, it becomes a one-line summary with the turn's duration, then the turn's tokens on a line of their own when the backend reported them (B.2, issue #1099), followed by the action log in a spoiler. The log is capped at the last 50 actions and truncated so that the whole message fits in `max_message_length − 200`. When the agent's program had another model answer than the turn's, whole or in part, the first line says so after the model, with the reason that the program gave, or none (B.2, issue #1941).
- **Status edits (issue #754; D41).** Zulip keeps every earlier version of an edited message, and Zulip Cloud's guidance is to edit a message only when something changes in an important way, about once a minute at most. The status message is edited when the turn's model becomes known, when the turn is stopping, when the backend is reconnecting or recovers, and with the summary when the turn ends. Its action list, plan and notes are refreshed only when they changed. From one edit gap (60 s) after the turn starts, the bridge looks every 30 s, and the first look that finds them changed edits the message once, the early view: most turns end within five minutes, and one early view of what the agent does costs one edit, even when the agent is slow to report its first action. An edit of the model, effort or state alone is not the early view. After it, a refresh comes at the first look that finds a change at least `status_edit_interval_s` after the last (default 300, at least 60: a lower value is a configuration error). Every edit of a message, whatever its path, goes through one place (`ZulipClient.edit`), which bounds each message:
  - two edits of a message are at least 60 s apart. A final edit may come sooner, the first for its message: the turn's summary (or the restart notice in its place, §7.8.1). It is meant as its message's last edit, and holding it back would show a finished turn as running. Once a final edit went out, a repeat waits for its gap like any other edit (issue #806). The message shows it already, unless the first never landed, or was that of a stop that timed out (§7.7) and the turn then ended. A repeat is the summary of such an end, a summary sent again at the next start of a bridge that died delivering the turn's answer, as at each start of such a crash loop, or one tried again after a failure: at a look at most once a gap, and by `redeliver`, `!status` and a reconnect, each try counted, since it may have landed. The store records that a message's final edit went out (`message_finals`, §6.2). A repeat held back is kept there too until it is sent, since the earlier one may have been counted without landing (#806): the answer and the end of the turn don't wait for it, a failure tries it again a gap later, and a start sends what an earlier run held, once its gap has passed. Only Zulip refusing it (a 4xx: it never lands) or the cap drops it, and, at a start, the sweep of a detached session's turns, whose status messages nothing edits again (§7.8.1, #1439);
  - a message gets at most 20 edits, a final one included. The others stop at 19, so that the final edit always has its slot; the 19th says that updates are paused, that `!status` shows the turn's progress, and that the summary comes when the turn ends. A summary whose edit can't be made, its slot spent by a failed one that may have landed, is posted as a new status message, and the post counts as that message's final edit: its repeat waits for the gap after it;
  - an edit that comes within its gap is held, one per message, merged with any later one (the newest content wins), and sent when the gap has passed, unless a final edit comes first; a held final edit is never replaced by one that isn't. One past the cap is dropped. Nothing queues edits without limit.

  The counts survive a restart (issue #757). A bridge that restarts in a loop (systemd restarts it 5 s after a failure) refreshes a surviving turn's status message at each start, as recovery does, and the bounds hold across the loop: at most 20 edits, at least 60 s apart but for the summary. Each bot's counts are kept in memory and in the store's `message_edits` (§6.2), for the 4096 messages it edited last, and taken up again at start. The store is written once per edit sent (once more for one Zulip refused, which doesn't count), never for an edit the bounds hold back or refuse. A last edit's time is kept on the wall clock, since a reboot starts the monotonic one again; one later than now, after the clock was set back, counts as now. The store forgets a message that won't be edited again, the status message of a turn whose end the backend confirmed and whose answer was delivered, and, as memory does, any message past the 4096 edited last. A stop that timed out (§7.7) is not confirmed: recovery may take its turn up again with that status message, so its count stays. A store write that fails can leave a row that memory no longer has (a message trimmed from memory, or one Zulip refused whose row couldn't be removed): within a process, a bot's rows are at most 4096 plus one per failed write, and each start trims them to 4096. The admin bot's counts stay in memory.
- **Final answer.** The rendered agent text (§11), in one or more parts.
- **Diff message.** If the turn changed files, one more message follows the final answer: one visible summary line (with the diff attached when it is too large to inline) and one spoiler with the file list and, when it fits, the patch (§11.8). It is always a separate message, never appended to the answer.
- **Bridge notes (issue #677).** What the bridge says on its own behalf, or passes on from the program the agent runs in, starts with one marker, so that a newcomer never takes it for the agent's words: `⚠️ **Bridge** (not <Agent>): ` for warnings and errors, `🔧 **Bridge** (not <Agent>): ` for information, where `<Agent>` is the bot's agent, Claude or Codex (Appendix B.4). It marks backend `Notice`s (§8.5, §9.4), each by its level; the ⚠️ lines posted into a topic: a failed session operation, a session that needs recovery (§7.3), answer delivery pending, an answer that could not be formatted, a missing diff, a rejected attachment, a failed or refused `!fork` (§7.11), a failed, refused or timed-out `!btw` (§7.13), a background job's end post (§7.14), a failed session creation and an expired message (§7.2, §7.8.1), and the one-time replies to a plain mention in a public channel or an empty topic (§4.3, §4.5); and the bridge's paragraphs inside an answer: a failed turn's error (§7.9), the sign-in guidance, a stop without confirmation, a stale turn that recovery ends (§7.8.1), a lost steer and a stopped background job. The card, the status and ⏳ waiting lines, the approval and diff messages, the `@user turn …` ping, the `⑂` lines, the `💬 btw` answers and replies to `!` commands keep their own forms, as do the sentinel's DMs. Text from elsewhere, such as a notice's, is redacted (§11.6), its NUL characters dropped first, before a marker or prefix goes in front of it, since the zuliprc rule matches whole lines. Peer context (§4.5) skips a message that starts with the marker, as it skips those.

### 4.10 Zulip API usage

Client:

- `zulip/client.py` is a thin async wrapper over `httpx`, using HTTP Basic authentication with the credentials from the zuliprc (`[api] email`, `key`, `site`).
- Send `User-Agent: zab/<version>`.
- Half of a surrogate pair, which an agent's JSON can escape (`\ud83d`) and no request can carry, is sent as U+FFFD, and two halves that meet as their character. A turn's final text is taken so as the turn ends, for its upload and a fork's report too (#1628).
- Read `max_message_length`, `max_topic_length` and `max_file_upload_size_mib` from the `register` response and never hard-code them. The test organization's (Zulip Cloud, feature level 511) were 10000, 60 and 10 MiB (DECISIONS, 2026-09-27, "Registration limits"); another organization's may differ.

Event queue:

- `POST /register` with `event_types: ["message", "reaction", "update_message", "subscription", "stream", "realm_user"]`, `fetch_event_types: ["realm", "subscription"]` (without `realm` the response lacks the limits above: DECISIONS, 2026-09-27), `apply_markdown: false` (so message content arrives as raw markdown), `client_gravatar: true` and `include_subscribers: true` (§4.5, "Multi-party channels"). A `stream` or `subscription` event forgets the cached privacy of the channels it names (all of them if it names none). **VERIFY** that a channel made public or private sends the bot a `stream` event (`op: update`, `property: invite_only`) on Zulip Cloud; the cache expiry of two minutes bounds the staleness meanwhile.
- Then long-poll `GET /events` with `queue_id` and `last_event_id`. Persist `last_event_id` for each bot (§6.2).
- On `BAD_EVENT_QUEUE_ID`, register again, then reconcile (§7.8.2).
- After a failed poll, poll once with `dont_block: true`, then retry undelivered answers (§7.8.2).

Endpoints used:

| Purpose | Endpoint |
|---|---|
| Identity | `GET /users/me`; `GET /users/{id}` (for `bot_owner_id`) |
| Channel privacy | `GET /streams/{id}` (`invite_only`, `is_web_public`), cached until a `stream` or `subscription` event about the channel, a new event queue, or two minutes |
| Send | `POST /messages` (`type: "stream"`, `to: <channel id>`, `topic`, `content`) |
| Edit | `PATCH /messages/{id}` with `content` |
| Fetch | `GET /messages/{id}`; `GET /messages` with a narrow of channel and topic, anchored after the last processed id, for reconciliation; with a narrow of channel, topic and `sender` (the bot's user id), from `anchor: "oldest"`, to find a moved card (§4.4). Zulip Cloud accepts a numeric `sender` operand: the waker's narrow uses one, and the server answered it live (DECISIONS, 2026-10-27, the live check of §13.4.2). A 400 still makes the bridge filter the topic's messages itself |
| Reactions | `POST /messages/{id}/reactions` |
| Upload | `POST /user_uploads`, which returns `url` (older servers return `uri`, **VERIFY**) |
| Download an attachment | `GET /user_uploads/{realm_id_str}/{filename}`, which returns a temporary URL to fetch |
| Typing | `POST /typing` with `type: "stream"`, `stream_id`, `topic`, `op` |

`update_message` events: when an event's `message_ids` include a known card id, update that session's cached location from `new_stream_id` and `subject` (the new topic). On feature level 511 a move carries `stream_id`, `new_stream_id` and the affected `message_ids` (DECISIONS, "M1 move verification", 2026-09-28).

Rate limits:

- The default limit is 200 requests per minute per user, and each bot is a separate user.
- The API client shares one rolling 60-second budget per bot (default 150 requests, including event polls and uploads) with the poster, honours `X-RateLimit-Remaining` and `X-RateLimit-Reset`, and on HTTP 429 sleeps until the reset time.
- Status edits are coalesced: only the latest content for each message id is sent. Each message's edits are bounded, at least 60 s apart and at most 20 (§4.9, "Status edits").
- Priorities, highest first: final answers, acknowledgements, status edits, housekeeping.
- Housekeeping (§7.1: confirming cards, reconciling topics) also leaves a reserve of the window to everything else: the poster sends a housekeeping request only while more than a third of the budget (50 of 150) is free in the window, checked when it would be sent, and only when no other request is waiting, so that housekeeping never makes a reply wait for the budget (issue #443).

Splitting: a message longer than `max_message_length` is split as described in §11.7. Topic names are truncated to `max_topic_length`.

## 5. Configuration

### 5.1 Files and directories

| What | Default location | Override |
|---|---|---|
| Config | `~/.config/zab/config.toml` | `--config`, or `ZAB_CONFIG` |
| Bot credentials | `~/.config/zab/<bot>.zuliprc` | per bot, in the config |
| State | `~/.local/state/zab/` (database, logs, lock files) | `bridge.state_dir` |

- Credential files must have mode `0600`. `zab doctor` fails if they don't.
- `config/zab.example.toml` is the reference example and must be kept in sync with this section.

### 5.2 Schema

```toml
[bridge]
machine = "laptop"               # shown on cards; default: short hostname
state_dir = "~/.local/state/zab"
projects_root = "~/src"          # where auto-cloned projects go (§5.4)
default_project = ""             # path used for channels without a [[projects]] entry (§5.4)
auto_clone = false               # clone `repo:` from the channel description (§5.4)
allow_public_channels = false
multi_party = true                 # owner-only mentions and shared context in multi-human channels
unmentioned = "all"              # "all" | "last": who gets a message without a mention (§4.5, #878); workshop VMs: "last" (§5.3)
mention_after_s = 120            # §4.8
status_edit_interval_s = 300     # §4.9: at least 60
max_concurrent_turns = 3         # per backend; extra turns wait with ⏳ (§7.10)
default_workspace = "shared"     # "shared" | "worktree" (§10.1)
service_path_prepend = []        # directories put first on the services' PATH (§13.1)
service_env = {}                 # extra environment for the services, e.g. { VIRTUAL_ENV = "~/venv" }
worktree_post_create = []        # argv run in each new topic worktree: no shell, 60 s, failures logged

[[bots]]
name = "codex"                   # local handle
zuliprc = "~/.config/zab/codex.zuliprc"
backend = "codex"                # key into [backends]
allow_user_ids = []              # combined with resolved allow_emails
allow_emails = []                # case-insensitive; both lists empty = bot owner

[[bots]]
name = "claude"
zuliprc = "~/.config/zab/claude.zuliprc"
backend = "claude"

[backends.codex]
kind = "codex"
binary = ""                      # empty = `codex` on PATH; zab init writes the absolute path
connect = "daemon"               # "daemon" (unix socket) | "spawn" (stdio child) (§8.1)
socket = ""                      # empty = $CODEX_HOME/app-server-control/app-server-control.sock
codex_home = ""                  # empty = inherit (~/.codex)
git_identity = "auto"            # who the agent commits as: "auto" | "Name <email>" | "off" (§5.5)
defaults = { model = "", effort = "", approval = "never", sandbox = "workspace-write" }  # approval: `never` alone (§7.6)

[backends.claude]
kind = "claude"
binary = "claude"
accounts = { main = "~/.claude" }  # name → CLAUDE_CONFIG_DIR
default_account = "main"
defaults = { model = "", approval = "bypassPermissions" }  # approval = --permission-mode
allowed_tools = []               # passed as --allowedTools when non-empty; absent = §9.5's list
disallowed_tools = []
steer = true                     # messages sent during a turn steer it; false holds them (§9.7)
claudeai_connectors = false      # the account's claude.ai connectors and cloud sessions in turns (§9.1)
task_tools = false               # the task tools, for the status message's plan (§9.4)
git_identity = "auto"            # as for Codex (§5.5)

[[projects]]
channel = "g2-torsion"           # channel name or numeric id
path = "~/src/Genus2Torsion"
workspace = "worktree"           # optional per-project override
subdir = ""                      # optional default working directory inside the project
backend_defaults = { claude = { account = "main" } }

[render]
auto_upload_ext = ["png", "jpg", "jpeg", "gif", "svg", "pdf"]
max_upload_mb = 10               # also capped by the server limit
diff_inline_max_lines = 300
# text files a final answer references, uploaded as <name>.<ext>.txt (§11.3)
auto_upload_text_ext = ["lean", "tex", "bib", "sty", "py", "sage", "gp", "m", "g", "mag", "txt", "md", "json", "csv", "toml", "yaml", "yml", "sh", "c", "h", "cpp", "rs", "jl", "log", "out"]
max_text_upload_kb = 512
max_text_uploads = 10            # per answer; 0 = off
refserve_url = ""                # the file server's base URL; empty = off (§10.7)
refserve_owner = "MathAgents"    # the GitHub owner whose repositories it serves (§10.7)

[lean]
reap_idle_minutes = 30           # stop Codex's idle Lean servers after this long; 0 = off (§7.12)

[jobs]                           # background jobs (§7.14)
report = true                    # a report turn when a job ends; per job: --no-report
report_min_minutes = 2           # a shorter job's report waits for a person's turn; per job: --report
max_running = 4                  # jobs running on the machine, all bots together: 0 to 64; 0 = off
max_hours = 12                   # each job's cap (RuntimeMaxSec): above 0, at most 168
max_memory_percent = 75          # all jobs together (zab-jobs.slice's MemoryMax): 10 to 90
```

Rules:

- Empty strings mean "use the agent's own default". The bridge passes only settings that are non-empty. Codex's `approval` is the exception: an empty one is refused (§7.6).
- Unknown keys are a fatal error that names the key and its file position.
- A `[jobs]` value outside the range its comment gives is a configuration error that names the key.
- Relative paths are resolved against the config file's directory, and `~` is expanded.
- `allow_user_ids` and `allow_emails` form one explicit allowlist, applying to topics,
  reactions and DMs. Only when both lists are empty does the bot owner apply. A
  configured email that has not joined or is hidden authorizes nobody, with no
  fallback to the owner. IDs can be used when a user keeps their email private.
- Resolve active human users at startup and after `realm_user` events. Match
  case-insensitively against visible `delivery_email`, otherwise `email`. Refresh
  existing actors too; loss of authorization cancels a pending login. Failed user
  refreshes discard email authorizations; explicit IDs remain configured.
- Before inviting participants, an organization administrator sets **Organization
  settings → Default user settings → Privacy settings → Who can access user's email
  address → Admins, moderators and members** (`email_address_visibility=2`; *Everyone*,
  `1`, works too). A participant's bots are members, so they can then read the
  participant's address, and the provisioning account, a Moderator, binds each row by it
  (ADMIN.md Q6). The trade-off: participants can see each other's addresses. Existing
  users keep their own setting. One who restricts it to admins and moderators is allowed
  by ID once provisioning has bound them and a rollout has written the ID; one who
  restricts it further (admins only, or nobody) can't be bound, and needs at least
  **Personal settings → Account & privacy → Who can access your email address → Admins
  and moderators**. These are
  [Zulip's default and per-user visibility controls](https://zulip.com/help/restrict-visibility-of-email-addresses).
  A hidden address appears as null `delivery_email` and a synthetic API `email`,
  so a configured real address cannot resolve ([API](https://zulip.com/api/get-users)).

### 5.3 Profiles

`zab init --profile personal|workshop` writes a starting config. `personal` is the default, and
`drew`, its name before issue #593, is an alias of it: the same config, byte for byte. The
profile's name is not written to the config, so a config written under either name loads the same.

- **personal**: shared workspaces by default and worktree mode per project. Codex runs in daemon mode with `approval = "never"` and the `workspace-write` sandbox. Claude uses `bypassPermissions` and one account, `main`, which is the CLI's default directory `~/.claude` (§9.2). `zab init` asks for no account: it writes that `[backends.claude]` table when it adds a Claude bot (`--backend claude`) and the config has no such table yet, and otherwise leaves that table as it is, accounts, `default_account`, `binary` and `defaults` included. Other accounts are added to `accounts` by editing the config (§5.2).
- **workshop**: the shared workspace; `default_project` set to the participant's repo; Codex with `approval = "never"` and `sandbox = "danger-full-access"` (the VM is disposable, and agents need `sudo`); Claude with `bypassPermissions`; `max_concurrent_turns = 2`; `allow_user_ids` set to the participant.
  The workshop VMs themselves get their config from `workshop/admin/push_config.py`, which differs: `allow_user_ids` with the participant's Zulip ID alone once the roster records it, and `allow_emails` with the roster e-mail only until then (#1459: from the first push after the ID is recorded, the address admits nobody); `default_workspace = "worktree"`, a worktree per topic (issue #36: in one shared checkout the agents overwrote each other's files and the turn diff mixed topics; `!new --shared` opts out); `max_concurrent_turns = 10` (§7.10); `mention_after_s`, the workshop's (`--mention-after-s`, from `admin.toml`; #711); `allow_public_channels = true`, since participants may make their sandboxes public; `service_path_prepend` and `service_env` with the agent's venv and elan; `worktree_post_create` running `lean-project --repair-all` (which `--lean-shared` installs) to link committed Lean projects to the shared Mathlib; default models, `model = "gpt-6.3-astra"` for Codex and `model = "claude-fable-5-2"` for Claude (the full name: Claude Code 2.1.311 resolves `fable` to `claude-fable-5-1`), Codex's at `effort = "high"` (Drew, Nov 18, #1074) and Claude's at `effort = "medium"` (#1098, to save the participants' usage; `--claude-effort` takes another level), which new sessions take (§7.2 step 2), on the agent's own default where it can't use its model (§7.9). The models are the release's, its `zab/pins.py`'s `CODEX_MODEL` and `CLAUDE_MODEL`, read from the release being installed: a release that names none gets no `model`, and the efforts alone; Claude's `steer` and `bridge.multi_party`, written out (`--no-claude-steer`, `--no-multi-party`); `bridge.unmentioned = "last"` (#1098; §4.5, "The rule `last`"; `--unmentioned all` writes the other), for a release that has the key (0.2.19 and later); and the `[render] refserve_url` of the deployment's file server, with `refserve_owner`, the workshop's `github_org` (`--refserve-owner`; #693).

### 5.4 Resolving a channel to a project

1. If a `[[projects]]` entry matches the channel by id or by name, use its path.
2. Else, if `bridge.default_project` is set, use it. The workshop profile sets it.
3. Else, if the channel description has a `repo: owner/name` line and `bridge.auto_clone = true`, clone into `<projects_root>/<name>` with the machine's existing git credentials, then use that path. Auto-clone is off by default.
4. Else, do not resolve; the router replies with the fix (§4.5 rule 7.4).

The path must exist and be a git repository. Otherwise reply with the problem and do not create a session.

### 5.5 Commit identity (issue #214)

`SessionSpec.git_identity` (a `GitIdentity(name, email)`, or None) is who the agent's commits are
made as. A backend sets `GIT_AUTHOR_NAME`, `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME` and
`GIT_COMMITTER_EMAIL` to it in every process the agent's tools run in, for every turn of the
session: Claude in the turn's environment (`turn_env`, §9.1), Codex through
the thread's `shell_environment_policy.set` (verified on 0.157.1: DECISIONS, 2026-10-11, "Codex
commit identity"). With
None it sets none of them and removes inherited ones, so the user's git config applies.

The core resolves it once per bot from `[backends.<kind>] git_identity`: `"auto"` (the default)
is the bot's Zulip full name and e-mail, for example `Claude · alice` and the bot's address, which
receives no mail, so no GitHub account can claim the commits; `"Name <email>"` is used as given;
`"off"` is None. It goes on every `SessionSpec` the core builds (create, open, fork), so a
session reopened after a restart keeps it. git keeps the original author when an agent rebases,
cherry-picks, amends or applies (`git am`) someone else's commits, and records the agent only as
committer; merges, reverts and new commits are the agent's (DECISIONS, 2026-10-11).

A Codex thread keeps the environment of the request that loaded it, and any client of the
app-server can load one: a terminal's `codex resume` does, in the terminal's own. So the bridge
gives each of its loads a mark, asks Codex for it after each resume, and starts no turn in a
thread whose mark it hasn't read since its connection took hold of the thread (§8.4, issue #1794;
the thread it has just started or forked is its own load). A thread that is loaded without the
mark is loaded again, or refused where Codex can't do that. One load is used without this
session's mark: after a `!detach` and an `!attach`, one with the first session's, whose commit
identity is the same (§5.6). A load of a release before #1794 has no mark, whatever the session's
record says of it: at the upgrade its thread is loaded again, or refused until no turn runs in it
and no client holds it.

**For the operator, once:** roll out v0.2.28, which brought this, with no Codex turn running,
with `if-idle` where the VM runs 0.2.27 or later. A topic whose Codex turn runs over that upgrade
is in `error` until a `!status` sent after the turn has ended, which posts its answer; `!stop`
doesn't reach the turn meanwhile. If another turn has ended in the thread before that `!status`,
the answer stays in Codex's thread alone.

### 5.6 The session's bot and id, `ZAB_BOT` and `ZAB_SESSION` (issues #248, #655)

`SessionSpec.bot` is the name (`[[bots]] name`) of the bot the session belongs to. A backend sets
`ZAB_BOT` to it in every process the agent's tools run in: Claude in the turn's environment
(`turn_env`, §9.1), Codex through `shell_environment_policy.set`, next to the commit identity
(§5.5). With `""` it sets nothing and removes an inherited `ZAB_BOT`. Like the commit identity,
the core passes it on every `SessionSpec` it builds (create, attach, reopen, recovery and fork):
the bot whose session it is.

One exception: a Codex thread keeps the environment it was loaded with. One that a turn or a
client holds at the resume, and that was loaded for the session it was `!attach`ed from, another
bot's with the same commit identity included, runs with that session's value until it is loaded
again: at the app-server's restart, or at a resume that finds it idle without a client, which loads
it again (§8.4). The backend resumes such a thread rather than refusing it, unlike an unknown
commit identity (DECISIONS, 2026-10-13).

It is the default bot of `zab history`, the read-only way for an agent to read another topic
without the zuliprc (§12.2): `zab history --list-topics [--match TEXT]` and `zab history
--channel C --topic T`. It is a default, not a permission: `--bot NAME` overrides it, and without
it `zab history` takes the config's only bot or asks for `--bot`.

`SessionSpec.session` (issue #655) is the zab session's id, `sessions.id` (§6.2). A backend sets
`ZAB_SESSION` to it the same way, in every process the agent's tools run in, next to `ZAB_BOT`;
with `""` it sets nothing and removes an inherited `ZAB_SESSION`. The core chooses the id before
it calls `create_session`, `fork_session` or, for `!attach ID`, `open_session`, so that the first
turn has it, and passes it on every spec it builds (create, attach, reopen, recovery and fork). The
same exception holds: a Codex thread reopened for another session keeps the old value until it is
loaded again. It tells `zab job` which session started a job (§7.14). A Codex sub-agent's shell has
its parent's value, as it has its `ZAB_BOT` and commit identity (DECISIONS, verification log,
2026-12-24, #655 V5). Like `ZAB_BOT` it grants nothing: the bridge attaches a job to a session only
after its own check (§7.14, "Which topic it belongs to"), so a job of a thread that keeps another
session's value is unattached.

**What a restart of the bridge changes for a Codex thread that is still loaded (issue #1794).** To
give a loaded thread another environment or other instructions, Codex must shut it down and load it
again, which ends the commands that its turns left running. A command that runs is worth more than
new instructions. So a thread that was loaded for this very session is resumed as it is (§8.4), and
what the bridge would give it now takes effect so:

| What has changed since the thread was loaded | When it takes effect |
|---|---|
| Model, effort, sandbox | At the session's next turn: each `turn/start` carries the session's own, and the approval policy, always `never` (§7.6) |
| The commit identity (§5.5) | The thread is refused until Codex has unloaded it (§8.6) |
| The bot or the session: a thread attached to another one while the bridge's connection held it | At this restart's reopen, which loads the thread again if it is idle and no client holds it. The commands it had running then end. Until then its shells have the first session's `ZAB_SESSION` |
| The bridge's instructions: a new release's, or `bridge.multi_party` | For the agent, with the next message: the first input after each reopen carries them (§8.4). As Codex's own developer instructions, only at the thread's next load |
| Codex's `config.toml`: MCP servers, `shell_environment_policy` and what else a load reads | At the thread's next load: Codex doesn't watch the file (by 0.177.3's source, not tried) |
| Codex itself | At its daemon's restart, which ends every command its turns left running, as before |

The next load comes with the daemon's restart (`!restart codex`, a VM's stop), or once Codex has
unloaded the thread, idle and without a client for a minute, as while the bridge is stopped. The
upgrade to the release that brought this still loads each such thread again, once it is idle and no
client holds it (§5.5): an earlier release's loads have no mark. The mark is an MCP server that is
always disabled, `zab-load-` and 16 hex digits, so a terminal's `/mcp` in such a thread lists it, as
`disabled (0 tools)` (seen on the test VM, Codex 0.177.3).

## 6. State

### 6.1 Store

- SQLite at `<state_dir>/zab.db` in WAL mode. Schema versions are tracked with `PRAGMA user_version`, and each migration is a numbered function. The store sets WAL and foreign keys, and leaves the automatic checkpoint and `secure_delete` at the library's defaults. Neither erases what a row held, so what must not be kept is never written (§6.3; DECISIONS, 2026-12-07).
- An update of a row by its fields (`Store.update`) writes nothing where the stored row holds every value already: SQLite compares it, never the bridge's copy in memory, so a row whose earlier write failed is still repaired by the next one (issue #1788).
- A `kv` value is the JSON zab wrote, with Python's `json`. Read by its key (`Store.get`), one that doesn't read, which only a hand edit puts there (bytes that strict UTF-8, -16 or -32 doesn't decode, a lone surrogate's included, or text that Python's JSON parser refuses, nesting deeper than it goes included), reads as absent and is logged by its key's prefix, once per key while the bridge runs, with the bot whose row it is, if it is one bot's (#1427), never failing the read; the VM's rule for a message without a mention (§4.5) takes the default for a stored value that isn't a rule, `null` included, logged too (#1370). What that parser takes reads, JSON's `\ud800` escape, and `NaN` and `Infinity`, which `json.dumps` writes for such a float, included, unless it has another shape than the key's readers take (`_SHAPES` in `store.py`; #1628): that reads as absent too, logged, and no read changes it; the bridge replaces or deletes it where it would a good one. A cursor (`catchup_cursor`, `catchup_pending`, `catchup_initial`, `peer_cursor`) reads so too when it isn't a message's id, an integer from 0 to 2^63 - 1, and `catchup_reconcile` when it isn't a boundary of them; one of the three `catchup_` cursors that doesn't read still says that the bot ran before, so its start isn't taken for the first, which would skip the messages sent while the bridge was down (§7.8.1). A `pending_delivery` row that doesn't read, or lacks what its readers take, reads as absent to each of them, logged, and stays in the store: the bot starts, and only that row's message is not delivered. A lone surrogate in the text of a job's report, which 0.2.26 or earlier stored for a command line with a byte that isn't UTF-8, is read as its escape (`\udcff`), and the report is delivered; so is one in a note that waits (§7.14). A later report prompt for the same end post doesn't replace it, but waits as a note, as beside a row that reads (§7.14). A row damaged while the bridge runs goes, as any other, once its message, which the bridge had read before, is delivered or waits as a note. The audience pruning reads no pending row, only whether one is there, a damaged one too, and keeps a snapshot that SQLite doesn't take for JSON text (`json_valid`); one it takes ages out by its channel and topic like any other, even if `Store.get` refuses it, such as one with bytes that aren't UTF-8, which `json_valid` doesn't check (#1427).
- A session's `settings_json` that isn't a JSON object, which only a hand edit leaves, stops no bot: its session's reopen fails, which puts that session alone in `error` (§7.8.1). It isn't read as absent, since the defaults could let its agent do more than the session allowed. `!detach`, then a mention, starts a new session. A byte that isn't UTF-8, in this or another text column of a `sessions` row, does stop the start: SQLite refuses the row (#1628).
- Each bot holds an exclusive lock file `<state_dir>/<bot>.lock` (`fcntl.flock`) for its whole lifetime (§4.2).

### 6.2 Schema

```sql
CREATE TABLE sessions (
  id              TEXT PRIMARY KEY,      -- zab session id (uuid4)
  bot             TEXT NOT NULL,
  backend         TEXT NOT NULL,
  native_id       TEXT NOT NULL,
  card_message_id INTEGER NOT NULL UNIQUE,
  stream_id       INTEGER NOT NULL,      -- cached card location (§4.4)
  topic           TEXT NOT NULL,
  workspace       TEXT NOT NULL,         -- the session's cwd (absolute); inside repo_root
  workspace_mode  TEXT NOT NULL,         -- shared | worktree
  repo_root       TEXT NOT NULL,         -- absolute path (§10.1)
  branch          TEXT,
  start_snapshot  TEXT,                  -- JSON-encoded Snapshot at session start (§10.5)
  settings_json   TEXT NOT NULL,
  state           TEXT NOT NULL,         -- idle | running | detached | readonly | error
  shared          INTEGER NOT NULL DEFAULT 0,
  last_sender_id  INTEGER,               -- allowed user to mention (§4.8)
  created_at      REAL NOT NULL,
  updated_at      REAL NOT NULL,
  parent_session_id TEXT                 -- the session a `!fork` copied (§7.11); NULL otherwise
);
-- a native session can be bound to at most one topic at a time (§4.6 !attach / !detach)
CREATE UNIQUE INDEX sessions_native ON sessions(backend, native_id) WHERE state != 'detached';
-- a topic holds at most one session per bot (§4.4)
CREATE UNIQUE INDEX sessions_topic ON sessions(bot, stream_id, topic) WHERE state != 'detached';
CREATE TABLE turns (
  id                INTEGER PRIMARY KEY,
  session_id        TEXT NOT NULL REFERENCES sessions(id),
  native_turn_id    TEXT,
  trigger_msg_ids   TEXT NOT NULL,       -- JSON list of Zulip message ids
  state             TEXT NOT NULL,       -- running | completed | interrupted | failed | superseded
  status_message_id INTEGER,
  final_message_ids TEXT,                -- JSON list; NULL until posted
  start_snapshot    TEXT,                -- JSON-encoded Snapshot for the turn diff (§10.5)
  pgid              INTEGER,             -- Claude only: process group of the running turn (§9.6)
  sender_id         INTEGER,             -- allowed user who triggered the turn (§4.8)
  started_at        REAL NOT NULL,
  ended_at          REAL,
  UNIQUE (session_id, native_turn_id)
);
CREATE TABLE approvals (                 -- written by releases before #1520 alone (§7.6)
  request_id  TEXT PRIMARY KEY,          -- backend request id
  session_id  TEXT NOT NULL REFERENCES sessions(id),
  message_id  INTEGER,
  kind        TEXT NOT NULL,
  state       TEXT NOT NULL,             -- pending | accepted | accepted_for_session | declined | cancelled | resolved_elsewhere
  created_at  REAL NOT NULL
);
CREATE TABLE inbound (
  message_id  INTEGER NOT NULL,          -- Zulip message id
  bot         TEXT NOT NULL,
  session_id  TEXT,
  disposition TEXT NOT NULL,             -- ignored: claimed, nothing taken in (a command, a
                                         --   message for another bot); idle stop skips it
                                         -- turn: a first prompt (!new, a mention, a !fork)
                                         -- delivered: to a session (a turn, a steer, held)
                                         -- attach: !attach ID | side_question: !btw (§7.13)
  handled_at  REAL NOT NULL,
  PRIMARY KEY (message_id, bot)          -- each bot of a bridge sees the message (D40)
);
CREATE TABLE held (
  message_id  INTEGER NOT NULL,
  session_id  TEXT NOT NULL REFERENCES sessions(id),
  sender      TEXT NOT NULL,
  content     TEXT NOT NULL,
  received_at REAL NOT NULL,
  PRIMARY KEY (message_id, session_id)
);
CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);  -- last_event_id:<bot>, upload cache, …
CREATE TABLE message_edits (             -- each message's edit bounds (§4.9, #757)
  bot         TEXT NOT NULL,
  message_id  INTEGER NOT NULL,
  edits       INTEGER NOT NULL,          -- the edits sent, Zulip's 4xx refusals excepted
  edited_at   REAL NOT NULL,             -- when the last went out, on the wall clock
  PRIMARY KEY (bot, message_id)
);
CREATE TABLE message_finals (            -- those whose final edit went out (§4.9, #806)
  bot         TEXT NOT NULL,
  message_id  INTEGER NOT NULL,
  pending     TEXT,                      -- a repeat of it held back, until it is sent
  PRIMARY KEY (bot, message_id)
);
CREATE TABLE jobs (                      -- the background jobs the bridge has seen (§7.14, #655)
  id              TEXT PRIMARY KEY,      -- the job's id: 12 hex digits
  bot             TEXT NOT NULL,         -- job.json's bot
  session_id      TEXT,                  -- the session it belongs to; NULL: unattached
  name            TEXT NOT NULL,
  state           TEXT NOT NULL,         -- running | ended | lost
  started_at      REAL NOT NULL,
  ended_at        REAL,
  result          TEXT,                  -- how it ended, from ended.json and stopped.json
  handled_at      REAL,                  -- when the watcher handled its end: posted, or none due
  end_message_id  INTEGER,               -- the end post, when there is one
  report_turn_id  INTEGER                -- the report turn (turns.id), when one started
);
CREATE TABLE job_posts (                 -- an end post being tried again (§7.14, #655)
  id          INTEGER PRIMARY KEY,
  bot         TEXT NOT NULL,
  session_id  TEXT NOT NULL,
  job_ids     TEXT NOT NULL,             -- JSON list: the jobs whose ends it posts
  sends       TEXT NOT NULL,             -- JSON: each send's tag and its jobs
  first_at    REAL NOT NULL,             -- its first try
  attempts    INTEGER NOT NULL,          -- the tries counted, each before it goes out
  next_at     REAL NOT NULL,             -- its next try
  unknown     INTEGER NOT NULL,          -- 1: the last send's outcome is unknown
  UNIQUE (bot, session_id)
);
CREATE TABLE turn_usage (                -- the token log: a turn's counts (#1108)
  id                  INTEGER PRIMARY KEY,
  ended_at            REAL NOT NULL,     -- when the turn ended
  backend             TEXT NOT NULL,     -- claude | codex: the kind, never a configured name
  input_tokens        INTEGER,           -- all input, the cache's reads and writes included
  cache_read_tokens   INTEGER,           -- NULL, for any count: not reported
  cache_write_tokens  INTEGER,
  output_tokens       INTEGER
);
```

`parent_session_id` came after the first release (#202). A store that opens a database without it adds it (`ALTER TABLE … ADD COLUMN`, under `BEGIN IMMEDIATE`) and keeps `user_version` 1: a VM keeps its database across a rollout, and an older zab, after a rollback, still opens it, reading and writing rows by column name. `message_edits` came later still (#757), and is created the same way (`CREATE TABLE IF NOT EXISTS`): an older zab never reads it. `message_finals` came after it (#806), created the same way. It is a table of its own and not a column of `message_edits`, because #757's zab writes `message_edits` rows by position: with a fifth column, a rollback to it would fail every edit-count write, and so every edit. A row of `message_finals` without its `message_edits` row, which #757's zab leaves when it forgets a message after a rollback, is deleted at each start. Columns are named in every write since #806, so that a later column breaks no rollback to it. `jobs` and `job_posts` came after it (#655), created the same way: an older zab never reads them. The rows of `message_edits` are bounded: a bot keeps one for each of the 4096 messages it edited last, and deletes a turn's status message's row once the turn's end is confirmed and its answer delivered, or at a start once its session is detached with its answer undelivered (§7.8.1). A store write that fails can leave one row more: the 4096 holds at each start, when the bot trims its rows, and within a process a bot may hold 4096 plus one row per failed write (§4.9).

**The token log** (`turn_usage`, #1108) came after `job_posts`, created the same way: an older zab never reads it, and leaves its rows as they are. What a participant may be told of it: *for each finished turn, the bridge on your VM notes when it ended, whether Claude or Codex ran it, and how many tokens it took, never anything you or the agent wrote; it keeps at most the last 1000 turns, and clears those older than a day when it next notes a turn or starts; the workshop's organizers can read the totals of the turns that ended in the last hour.*

- **What a row holds:** the columns above, each a number or the backend's kind. No id of the turn or the session, no bot, topic, model or cost. A model's name is left out because a turn can use several (its sub-agents'), and a custom one is a name from the VM's config. A count in any other type than a whole number from 0 to 2^53 − 1 is kept as NULL.
- **When it is written:** once, when the bridge takes the turn's completion, before its answer is posted, in a transaction of its own just after the write that keeps the turn's total (`turn_tokens:{turn}`). That total, never deleted, marks the turn as counted: a retried delivery, a restart or a replayed event adds no row. A write of the row that fails, at its deletions or its commit too, leaves the log as it was, is logged once per process, and fails no turn; that turn stays uncounted.
- **Which turns:** each that ends with counts, whether it completed, failed or was stopped. A stop that timed out (§7.7) is counted at the turn's real end. A turn that runs on in a session detached meanwhile is counted too, by the session's actor, or by the new session's once an `!attach` has taken the turn over; where the first has counted it already, as when another bot attaches the session just as the turn ends, its total goes with the turn and it isn't counted again. After a restart such a session has no actor (§7.8.1), and its turn is not counted: no backend gives counts for a turn that a restart cut across (below). Claude's counts include its sub-agents' where its summary gives them per model (Appendix B.2); Codex's are what its thread's reported totals grew by over the turn (B.2); whether those hold its sub-agents' isn't established.
- **What it lacks:** a turn whose backend gave no counts: a Claude turn whose process ended without a `result`, as when a restart of the bridge interrupted it; a Codex turn that ended while the bridge was down; and the first turn of each Codex thread that a restarted bridge resumed, that `!fork` made, or that `!attach` bound with no turn of it seen since the bridge started, since Codex gives no total to subtract before it (`thread/tokenUsage/updated` comes during the turn). Also a detached turn that ends while an `!attach` of its session by the same bot waits for the backend, a `!btw` (§7.13), whose backend call gives its answer alone, and a turn whose row could not be written, or whose bridge died between its total's write and its row's. So its totals can be less than what the turns that ended used. Nor are an hour's totals what the agents used in that hour: a turn's whole usage is counted at its end, however long it ran, and a running turn's not yet.
- **How long:** at most the newest 1000 rows, about 44 KB, for a day. A row past either bound is deleted when the next turn is counted, and one past the day also when the store is next opened; so an idle VM keeps its last rows until then. A row more than a minute ahead of the clock, written before the clock was set back, is counted by no read and deleted at the same times.

### 6.3 Invariants

- **Inbound.** Record the message id in `inbound`, for the bot, before acting on it. Never act on a message id that is already there for that bot.
- **Final answers** are rendered once and posted at least once (#1385). Their parts are kept in `kv` as `answer_parts:{turn}`, before the first is posted, with a digest of the completion they render (its status, text and error kind), whether they hold anything besides the `!login` line itself, whether they stand for no answer, and whether the turn is long (§4.8). Whether the `!login` line follows them is decided by the completion being delivered: a sign-in failure posts it after any parts but that line alone, whichever completion they render (#1442). The digest and whether the turn is long are kept at the completion's first try, before its status edit, decided by the turn's own duration, so that a retry later, or after a restart, doesn't make it long. A retry (`!status`, `redeliver`, recovery, §7.8) posts the parts left, never a new render, which could come out longer or shorter, or fail. Three exceptions. The fallback note of a render that failed, while Zulip has refused it, gives way to a new render, as nothing posted must come before it; whether the turn is long stays as it was decided. What stands for no answer, "(no final message)" or the `!login` line, while Zulip has refused it, gives way to the answer that another completion of the turn brings (#1442). Another completion of the turn (the real one after a stop's own note, §7.7) is delivered afresh: in one write its parts, `final_message_ids`, the later messages' ids below and the other bots the note's diff named (`diff_overlap:`) are cleared, and it posts its own answer, diff and ping after what the note posted. The record says whether the completion was a stop's note; any other text for the turn, such as its own `TurnCompleted` after recovery began its delivery from the backend's summary, takes up the parts kept, but where they stand for no answer. A part that is blank, which Zulip refuses, is left out. A part not posted that is longer than Zulip's limit as the client last read it (at a start, or with a new event queue), which can fall between a render and a retry, is split again to it as the renderer splits (§11.7), and kept so. Set `final_message_ids` immediately after each successful post. The messages after the answer, the diff or its note, the `turn …` ping (§4.8) and the `!login` line (§4.6), are each posted at least once, after every part, the line after the diff, and kept by id (`diff_message:`, `turn_ping:`, `login_line:`) until the turn settles, so that a retry skips each one recorded. Of a sign-in failure without an answer, whose one part is the `!login` line itself, the diff or its note goes before that part, also when another completion of the turn takes the part up, and its id is kept in `diff_message:` alone, since `final_message_ids` counts the parts posted (#1442). A crash between a post and its database write can duplicate that one message; that is the only tolerated duplicate. A turn left pending by a release that kept no parts is rendered again at its retry, as it was.
- **A completion** stays in `kv` as `completion:{turn}` from the turn's end until it settles, which deletes it with the turn's other rows above, for the retry (§7.8.2), and with the mark that the turn's "Answer delivery is pending" note went out (`completion_warning:{turn}`), which keeps a retry from posting it again (#1439). The real completion of a turn that a stop's note settled (§7.7) sets the turn's row back to `delivery_pending` in the same write, so that a restart while it is delivered takes the turn up again (#1442). The name kept with the turn's sender (`turn_sender:{turn}`, §4.8) is not one of these rows, and the start below keeps it, since a re-attach that takes the turn over moves it to its new row. Releases before #1439 set `completion:{turn}` to `null` and kept that row; the store deletes such rows each time it opens. A turn still waiting, of a session detached before or during the bridge's start with no actor, has `completion:{turn}`, the turn's other rows above and `completion_warning:{turn}` deleted at that start, its state unchanged: one `delivery_pending`, or one left `running` with its `completion:` row by a bridge stopped while it delivered the answer (§7.8.1, "Detached sessions"). So has a settled turn of such a session that still has its `completion:` row, which releases before #1439 left there, and at each start a settled turn of any session loses the `completion_warning:{turn}` those releases never deleted. The completion keeps no `native_diff`, which nothing reads and which can hold a change the topic's diff hides (§10.5, §11.4; #1439); a pending row an earlier release wrote with one is rewritten without it when the session's actor is made. Of its error it keeps what a failed turn posts (NULs dropped, redacted, cut to at most 1000 characters, redacted again), and of a sign-in failure (`AUTH`) the kind alone (#1382), as does the session's actor in memory: that text can carry what a sign-in gives, such as an account's e-mail or a login URL's code, which redaction leaves, and the database's log and free pages keep what a row held after it changes (§1.2, §6.1). The backends keep their last completed turn in memory, error included, for recovery (§7.8.1); nothing writes it.
- **Held messages** survive restarts (§7.5).

## 7. Core behavior

The session card is an immutable anchor. Use `!session` for changing details;
turn/state/settings updates never edit or replace the anchor (Appendix B.1).

### 7.1 Startup

1. Load and validate the config, open the store, and take the bot locks.
2. Start the backends.
   - `Backend.start()` must not raise because the agent is unavailable (for example, the Codex daemon is not running). It returns, emits `BackendStatus(up=False, message=…)`, and retries internally with backoff (§7.8.3).
   - While a backend is down, its methods raise `BackendUnavailable`, and its bots reply "backend unavailable: <message>" to new messages.
   - When it recovers, it emits `BackendStatus(up=True)`, and the core reattaches that backend's active sessions (§7.8.1).
3. Reattach the active sessions of every backend that is up (§7.8.1).
4. For each bot:
   1. `GET /users/me` to learn its identity.
   2. Resolve the allowlist (§2 "owner").
   3. Look up emoji names (§4.7).
   4. Register an event queue.
   5. Catch up (§7.8.1): create an actor for every session without a request, confirm the cards of sessions with work in flight (§4.4), recover pending creations, and replay the combined feed.
   6. Start the listener.
   7. Housekeeping, in the background (issue #443): confirm the cards of recent sessions (§4.4), then reconcile their topics (§7.8.2), through the budget's housekeeping lane (§4.10). The recovery from an event-queue loss ends the same way (§7.8.2).

The message that woke the VM is answered in step 5, without waiting on step 7, whose cost
grows with the number of sessions: on the participant test VM (Oct 18) the claude bot's 86
sessions took about 260 requests against its 150 a minute, and the waking DM waited about
80 s for its answer instead of about 20 s.

### 7.2 Creating a session

1. Parse any `!new` options.
2. Resolve the project (§5.4), the workspace mode, and the settings (built-in defaults < backend defaults < project `backend_defaults` < `!new` options). An empty value clears what the layers before it set: the agent's own default then applies (§5.2), or, for `account`, the backend's `default_account`. The session's row stores the result, and the session keeps it, a cleared value included, across restarts and upgrades, until `!model` or `!effort` changes it (§7.9): a default changed in the configuration is for new sessions (#1074, #1588, #1704).
3. `WorkspaceManager.prepare(...)` (§10.1): creates the worktree if the mode is `worktree`, makes sure `.zab/` is excluded, and returns `repo_root`, `cwd`, `branch` and `base` for the card. Then `WorkspaceManager.snapshot(...)`, stored as the session's `start_snapshot` (§10.5).
4. `backend.create_session(spec)` with `spec.name` = topic name and `spec.context_prompt` = Appendix A.1.
5. Post the card, then insert the session row with the card's message id and location.
6. Deliver the triggering message as the first turn (§7.3).

If any step fails, reply with ⚠️ and the error, clean up (remove a worktree that was just created), and create no session row. A step that fails because Zulip does not answer (a transport error or a transient Zulip error, at the card) is cleaned up the same way, without a reply: the triggering message stays pending, and the session is created from step 1 once Zulip answers again, before any later message is handled (§7.8.2). At startup, Zulip failing this recovery fails the start, as a failed replay does. A pending first prompt is never executed once it is older than the catch-up's two-hour limit (§7.8.1), whether its retries keep failing for a reason of their own or never ran: it gets one ⚠️ reply that links to it, and is dropped (without the reply if Zulip refuses it with a 4xx). One whose sender is unknown, because the user list could not be fetched (a failed refresh empties it, to fail closed), is kept until the sender can be checked; one whose sender a fetched list doesn't include is dropped (issue #534).

### 7.3 Delivering a message to a session

Each delivery is a `UserInput`:

- the text, with the mention and options removed;
- the attachments, downloaded into the workspace inbox (§10.3), with their paths appended to the text as `[attached: .zab/inbox/…]`;
- a fresh `client_id` (uuid4);
- with a turn's start, where a turn of the session has completed, what to tell the agent if its own record of it is gone (`if_lost`, §9.8, #1811).

What happens depends on the session state:

| State | Action |
|---|---|
| `idle` | Start a turn (§7.4). React 👀. |
| `running`, and the backend can steer | `backend.steer(...)`. React ↪️. If steering is rejected (for example, the turn just ended or cannot be steered), fall back to holding the message. When the backend reports that the agent took it in, an `ItemCompleted(USER_MESSAGE)` with the input's `client_id`, react ✅ as well (issue #654): Codex's `userMessage` item (§8.5), Claude's echo (§9.4). Both come at the agent's next step, after the tool call that runs. |
| `running`, and the backend cannot steer | Hold the message (§7.5). React ⏳. |
| `readonly` or `detached` | Ignore it. |
| `error` | Hold the message. Reply once that the session needs recovery and that `!status` retries it, or, where its settings in the store can't be read, that `!detach`, then a mention, starts a new one (#1628), also while its turn's row is still running (a reopen refused while the turn ran, #830). A ⏳ notice already under held messages, such as one caught up at startup before the reopen failed, is edited to say so. A command that waits for the session (§7.8.1) gets the line each time, unmentioned too: the earlier one is struck out (#1646). Where the session is open and the turn of the messages held before the command can't start, that line, and the one that each failed start posts, go on: "If a turn still can't start, !queue clear drops every message held here, and the held commands then run." |

### 7.4 Turn lifecycle

1. Before starting the turn, take `WorkspaceManager.snapshot(...)` and store it as the turn's `start_snapshot` (§10.5).
2. `turn_id = backend.start_turn(session, input)`. Insert the turn row, post the status message ("⏳ Working…"), and set the session state to `running`. The start and the row's insert are admitted under the admission gate (§7.4.1).
3. On `ItemStarted` and `ItemCompleted`, update the action log. The status message is re-rendered on a timer (§4.9), not on every event.
4. On `PlanUpdated`, render the steps as ☐, ◐ or ☑ in the status message.
5. On `TurnCompleted`:
   1. Finalize the status message (Appendix B.2).
   2. Compute the turn diff: `WorkspaceManager.diff(ws, turn start_snapshot)` (§10.5).
   3. Post the final answer (`Renderer.render_agent_text`, rendered once, §6.3), then, if files changed, the diff message (`Renderer.render_diff`, §11.8). After a sign-in failure the `!login` line comes last (§4.6).
   4. Record `final_message_ids` and set the session state to `idle`.
   5. Mention the owner if §4.8 applies.
   6. If messages are held, start the next turn with them (§7.5).
6. If the final text is empty, or holds nothing but NULs and blanks, which the renderer drops and Zulip refuses (#1385), post "(no final message)" and the diff, if any. A render whose parts are all blank counts as no answer too.

A turn completed with status `interrupted` or `failed` follows the same steps, but the status line starts with ⏹ or ❌, and failures render the `ErrorInfo` as described in §7.9.

#### 7.4.1 The admission gate (issue #996)

A rollout of idle VMs alone (`push_config.py --if-idle`, `workshop/admin/README.md` §2.4) must stop the bridge without interrupting a turn. A check for running turns followed by a stop leaves a race: a turn started in between dies with the stop (a Claude turn's process, §9.1). So the bridge admits turns under a gate (`zab.core.admission`):

- **Admission.** Step 2 above runs under a shared `flock` on `<state_dir>/admission.gate.lock`, a name no bot's lock (`<bot>.lock`, §7.1) can have. Under it the bridge reads the gate file, `<state_dir>/admission.gate`. If the file is absent, or stale (below), it starts the turn and inserts its row before it releases the lock; a stale gate is removed only there, under the lock. A look outside the lock, which spares the turn's preparation while the gate is closed, removes nothing. If the gate is present, it starts nothing: the messages stay held (§7.5), with ⏳ on each and one note, "⏳ Waiting: zab is being updated on this VM. …", and the session looks again every 5 s. They run once the gate opens or goes stale, with a restart in between or not (§7.8.1), and the note becomes the turn's status message.
- **`zab gate close`** (§13.1) creates the gate file, then takes the lock exclusively. That waits for every admission under way, 60 s at most, after which it opens the gate again and fails. Under the lock it touches the gate file again, then reads the running turns, zab's last activity, the background jobs and whether a sign-in holds its mark (below). Every turn whose row the bridge stored before the gate closed is in that read, as is one whose admission removed a stale gate meanwhile, under the shared lock; and none is admitted after. A turn the backend took without its row being stored is not in it: one whose insert failed is interrupted under the lock, best effort, and one whose start the Codex daemon took while its answer was lost runs in the daemon, which the bridge's stop doesn't end. The message that started either counts as activity, which a rollout's idle check reads too. It closes the gate only while a running bridge holds the gate's mark, `<state_dir>/admission.bridge.lock`, which `zab run` holds shared from its start to its end; otherwise (no bridge runs, or one of a release before the gate, which admits turns whatever the gate says) it opens the gate again and fails. It runs as the bridge's user only. The lock files are 0644 and locked through read-only descriptors, so one made by another user never blocks the bridge. It leaves the gate closed: its caller then stops the bridge, or opens the gate again with `zab gate open`.
- **The gate is never left closed.** `zab gate open` removes it: `push_config.py` opens it once the new release's bridge is installed and started, and in its `finally`. The bridge removes a gate older than 5 minutes, or as far in the future, under the lock, at an admission and at its start: a rollout stops the bridge within seconds of closing it and opens the gate once it has started the bridge again, so its run died. A gate that isn't stale is kept at a start, once the bridge holds every bot's lock (§7.1 step 1): the rollout that closed it may still be under way, its own starts of the bridge among them, or a crashed bridge may have been restarted between that rollout's close and its stop. A second `zab run` beside a live bridge fails on its lock first, and touches nothing.
- **Sign-ins (issue #1196).** A `!login` sign-in (§4.6) is admitted as a turn is: under the shared lock the bridge reads the gate, and if it is open, takes the sign-in's mark, `<state_dir>/admission.signin.lock` locked shared, which it holds until the sign-in ends. `zab gate close` reads the mark under its exclusive lock (`sign_in`), so a rollout of idle VMs skips a VM with a sign-in under way, and none begins behind the gate. A `!login` sent while the gate is closed begins nothing: the bot answers it once by DM, "⏳ Waiting: zab is being updated on this VM. …", and looks again every 5 s, and the sign-in begins once the gate opens or goes stale. What the owner sends meanwhile is no code: the sign-in, once begun, takes only a reply sent after its prompt, by Zulip's message IDs, so that a reply handled late while the listener lags is no code either (#1223), and a command meanwhile is answered that the sign-in waits. If the bridge stops first, the bot says to send `!login` again; an owner who leaves the allowlist meanwhile has the sign-in ended as cancelled. Nothing of the sign-in is persisted, and the kernel releases the mark with its bridge.
- **Out of its scope.** A side question (§7.13) is no turn: a stop cuts one short, as any restart does. A turn started outside the bridge, such as a terminal client's on a Codex thread (§8.6), isn't the bridge's to admit.

### 7.5 Held messages

Messages that arrive while a turn runs and cannot be steered are stored in `held`. When the turn ends, they are delivered as a single turn whose text is:

```
[N messages arrived while you were working; the newest takes precedence]
HH:MM <sender>: <text>
…
[end of held messages]
```

- `!stop` does not drop held messages; `!queue clear` does.
- Held messages survive restarts.
- If a delivery fails, the messages stay held, and delivery is retried when the next message arrives or on `!status`.

### 7.6 Approvals

**Codex doesn't ask (#1520).** `never` is the one approval policy zab sends Codex, wherever it sends one: on `thread/start`, `thread/fork` and each `turn/start` (§8.4). A turn of the bridge's runs its commands without asking anyone; what bounds them is its sandbox (§5.2). Claude's permission modes are §9.5's, unchanged.

**A session with another policy is refused, never run without asking,** which its owner may have set it to prevent. Another policy is Codex's `on-request` or `untrusted`, a value Codex doesn't know, or `""`, with which Codex's own setting would hold. The policy is the one zab stores for the session, never the one Codex reports for its thread: another client can change that one after the report, and before the turn.

| Where the policy is set | `never`, or not set | another policy, or `""` |
|---|---|---|
| a new session: the config's backend or project `defaults`, or `!new --approval`, which goes before them (§7.2) | runs | nothing is started, no thread and no session |
| an existing session: its stored settings, whatever the config says since | runs, `never` sent with each turn, also when another client changed the thread's policy | its next message isn't steered into a running turn, which may be a terminal's (§8.6), and starts none, and the session goes to `error`; `!fork` makes no fork |
| `!attach`: the last binding's stored settings, else the config's | runs | the session is bound, then as an existing one |

The refusal's line in the topic says why, and how to go on: `!new --approval never` with a mention of the bot, in a new topic or after `!detach`, which works whatever the config says. Without the mention, the command can go to the VM's Claude bot too, or to it alone (§4.5), and Claude has no such mode. `!session` shows how to go on with the refused session in a terminal, where Codex can ask. `!status`, `!stop`, `!detach` and `!btw` (§7.13, `never` and read-only) work as in any session. A refused message stays held, and its session is in `error` (§7.3): each `!status` and each start of the bridge tries the message again, and the line comes again; `!btw` answers once `!queue clear` and then `!status` have been sent.

The bridge starts with such a config, whose Claude bot and commands need it too. A warning in its journal, and a failure in `zab doctor`, name each of its keys that sets another policy, with what to write. `answer_external_approvals`, which old configs hold, is read and does nothing; `true` gets a warning too.

A request that Codex sends all the same, as in a turn begun before the upgrade, is declined (§8.5).

**The core has no approvals** (#1520): no event, call, message, command or reaction for one, as neither backend asks. `!approve`, `!approve-session` and `!deny` are unknown commands (§4.6). The `approvals` table stays, for a VM that goes back to an earlier release and for idle stop, which reads it (ADMIN): opening the store settles a request that an earlier release left `pending`, as `resolved_elsewhere`, since nothing can answer it. Its message in the topic stays as it was.

### 7.7 Stopping

- `!stop`, or 🛑 on the status message, calls `backend.interrupt(session)`. Neither stops a background job: `!stop NAME` and `!stop jobs` do (§7.14). With Codex, a command that the turn or a sub-agent runs at that moment goes on, the one that the turn waits for included, until it ends by itself, the agent stops it or its thread shuts down (§8.4, #1808); Claude's commands are stopped with the turn, but for the cases that §9.6 lists as not covered. A 🛑 is for its status message's turn: one handled when another turn runs, as after waiting for a reopen (§7.8.1), is dropped (review of #1090). A turn whose answer waits for Zulip (§7.8.2) has ended, and the backend's interrupt would reach a newer turn that a terminal client runs in the session by then (§8.6): a 🛑 for it is dropped too, and a typed `!stop` is answered as with no turn running (below), with a line that says that the answer waits and that `!status` sends it (#1801).
- The status message immediately shows "⏹ stopping…".
- If no `TurnCompleted` arrives within 30 s, the bridge marks the turn `interrupted` itself, posts a warning, and sets the session state to `error`. A later `!status` probes the backend and clears the error once the backend reports the session idle. Another `!stop` before that, or a 🛑 on the turn's status message, also asks the backend, with `open_session`, whether Zulip took the warning or refused it (#1805): if that very turn is the one that runs, it is interrupted again, the bot says so, and the session stays as it is, in `error`, with no new 30 s. If it isn't, what the backend told is taken up as at a `!status`, with the turn's answer posted if the backend has it, and `!stop` is answered as with no turn of the session running (below): never the stop of another turn, such as a terminal client's. Until the backend is idle or the turn's end comes, the turn's slot stays held, unless the session is detached or the bridge restarts, and a `TurnCompleted` that the session handles is delivered after the warning. A `!status` or a reconnect that finds the backend idle still delivers the turn's answer: from the snapshot, if its `last_turn` is that turn, or by its `TurnCompleted`, if that already waits in the queue, until which the session stays in `error`. Only where there is neither is the turn given up, and a completion that comes after that is dropped (#1442). When Zulip refused the warning, `!status` posts it first and changes nothing else: its reply, "⚠️ Error: session needs recovery; use !status again · pending answer delivery retried", asks for the `!status` that probes (#1442). The turn's row id is kept as `unconfirmed_turn:{session}` until its completion is stored or the backend is idle without one (a start also drops it where the session is detached or another turn is under way), so that a restart takes the turn up too. Where another turn runs by then, the answer is posted before that one is followed if the backend's snapshot holds it.
- **With no turn of the session running** (#847), `!stop` calls `backend.stop_subagents(session)` when `capabilities.stop_subagents` is on (Codex, §8.4): a turn can end while a sub-agent it spawned runs on (§8.5), and its answer would never be posted. The backend stops those sub-agents without loading or resuming the session, and the bot says how many it stopped. Codex finds them among the daemon's loaded threads (§8.4), which hold every running sub-agent, one started before the bridge's last restart included (#858). A backend that can't rule one out, because it can't see them all or a look failed in part after it stopped some, reports `unseen`, and the bot adds that not every one could be checked; with none stopped it then says that no sub-agent the bridge saw start is running, never that none was, and unmentioned that zero is gated like any other (§4.6). Codex reports `unseen` only for a look that failed in part (Codex round 2 on #861). When it stopped none of a thread it started, the bot answers "No turn is running, and no sub-agent was"; a backend that couldn't stop or check every one, and stopped none, raises, and the bot says that one may still run. A turn the core doesn't drive, such as a terminal client's on a thread it loaded (§8.6), may run on the session: its sub-agents are that turn's, so the backend stops nothing and raises `TurnElsewhere`, and the bot says that a turn started outside Zulip is running there. Claude has no such hook: a background sub-agent belongs to its turn's process, which runs until the sub-agent ends or the CLI stops it (§9.7), so it is stopped as a running turn, and with no turn running `!stop` answers "No turn is running". Never "Unknown command". Unmentioned, §4.6 says which bot answers.

### 7.8 Recovery

**7.8.1 Bridge restart.** For each session in the store whose state is not `detached`:

1. `backend.open_session(native_id, spec)`.
2. For turns left `running`:
   - **Codex** (the daemon kept running): `SessionInfo.active_turn_id` and `SessionInfo.last_turn` describe the thread.
     - If the stored running turn equals `last_turn.turn_id`, it has completed. Post its final answer unless `final_message_ids` is already set, and finalize the status message with `last_turn.status` and `last_turn.error`.
     - If it equals `active_turn_id`, it is still running; resume tracking it.
     - If it is neither, mark it `interrupted` with a warning.
     - A running turn the store does not know about (for example, one started in the TUI) is tracked like any external turn (§8.6).
   - **Claude** (per-turn processes):
     - If the turn's `pgid` is still alive and its leader's command line contains `claude`, kill the group: SIGTERM, then SIGKILL after 5 s. Such a group survives when the bridge crashed or was killed, because each turn runs in its own session (§9.1).
     - Then mark the turn `interrupted`, and edit its status message to "⏹ interrupted by bridge restart; send a message to continue".

On startup, capture the bot's highest handled message ID before the replay (after an
event-queue loss, when the listener finds the queue gone).
With no inbound history or saved cursor, initialize at the newest message and skip
replay. Expiry notices obey normal addressing: only input for this bot receives one.
Page through its combined feed after that ID (100 messages
per fetch through the poster), preserving message flags. This also recovers new topics,
sessions idle for more than seven days, and DMs. Only requests from the last two hours
are executed, including in existing session topics. Older authorized messages receive
one notice per topic or one-to-one DM: "This message arrived while your VM was off;
send it again if it's still needed." Normal authorization still applies. A durable
ID-only catch-up cursor suppresses overlap with queued live events, including login
DMs whose contents must never be persisted. With no prior inbound ID or cursor, scan
from the beginning using the same age limit. Event-queue recovery (§7.8.2) runs the
same topic reconciliation and catch-up.

Topic reconciliation (§7.8.2 step 5) is housekeeping, at startup as after an event-queue
loss: it runs after the replay and the start of the listener (§7.1), from the boundary captured before the
replay, the catch-up cursor and each session's newest inbound message. What it finds is
measured against that cursor, not the one the replay advanced, and claims keep it from
handling a message twice. It handles nothing newer than the last message the replay read:
those are the listener's, and a claim ahead of the listener would raise the next catch-up's
anchor (the newest claim) past DMs and new topics not yet read (e2e scenario 4 on #447:
an event queue lost during the housekeeping). The boundary stays in the store (`catchup_reconcile:<bot>`)
until reconciliation finishes, so a restart in between reconciles from it again. After
an event-queue loss, recovery stops the housekeeping if it is still running, and starts it
again after its own replay, from the older of the two boundaries. Recovery used to
reconcile inline, before its replay: a request or two per session, before the answers
Zulip had refused and the gap's messages. E2e scenario 4's answer after the block grew with
the test VM's sessions, from 3 s on Oct 19 to 547 s on Nov 6, and missed its 600 s bound
at v0.2.19's candidate (#964).

Backend events queued while the bridge was starting can arrive after the reopened
session's summary has already settled their turn. A late event of a settled turn is
dropped; it is never a new terminal turn (e2e scenario 2). The summary never settles a turn
whose own `TurnCompleted` already waits in the session's queue, behind the reopen: a turn
that ended while the reopen waited for its backend call, such as one caught up during
startup that failed at once. Its queued events settle it, so that its status names the
model, effort and actions it ran with, which a summary lacks (issue #1079), with the summary's
final text: after a Codex reconnect, the completion's may be an earlier message's, or none.
Only the bridge's notes that end the completion's text, such as Codex's that sub-agents still
run, are kept after it (issue #1227). Until then it runs no more: a 🛑 for it is dropped, and a
typed `!stop` is answered as with no turn, never the stop of a newer turn a terminal client
runs; a stop timeout queued before its completion is dropped too; and a held command waits for
the prompts sent before it, as with no turn. A
completion still in the backend's queue, which the pump hasn't handed the session yet, isn't
seen: that turn is settled from the summary, as before, without its settings and actions.

**An answer the bridge didn't hear** (#1799). A Codex turn's last message can come while the
bridge is away, and the turn's end after the bridge has read the thread, or once it is connected
again. The end of a turn that completed carries its answer (§8.5), and that is posted. One case
differs: where the bridge, once it is back, hears an interim message that the same turn wrote
after its answer, as after a steer, and no other answer, it posts that message, the last one
that it heard, as it does for a turn that it heard whole. The end of a turn that was stopped or
failed, or that wrote interim messages alone, carries none: the topic shows the last message
that the bridge heard, or "(no final message)". A stored turn that another ended turn follows in
the thread is marked as no longer active, as above, without its answer, unless its own
`TurnCompleted` waits in the session's queue. A turn that ends in a session that a failed reopen
left in `error`, a terminal's too, leaves it there, not `idle`: it is still to be reopened, as
below.

Each session calls `open_session` itself, as one step of its serialized actor, and
reconciles the result in that same step: at startup, on `BackendStatus(up=True)`
(§7.8.3), when its card becomes visible again, on `!status`, and after `!attach` has
posted the card. A turn the session began before
that step, such as one for a new topic caught up during startup, is in the snapshot;
no snapshot older than the turn ever judges it (e2e scenario 14). `!attach` also
reads the session once before it has an actor: a binding that new has no messages to
start a turn with, and the snapshot in the actor then settles what changed meanwhile.

The sessions of all the bots of one backend reopen in one round, one `open_session` at
a time. Those with something to do go first, in the order they come: a turn to settle or to
track, a message or a command held, caught up or in the session's queue, a `!fork` or a
`!btw` that waits. What comes for a session during the round, a `!status` too, brings it
forward. Each waits for at most one of those with nothing to do, the one whose reopen is under
way when it comes to its own (for a message caught up, once its ⏳ is out); the others come
after them (issue #1788). With one queue for all, a message caught up at a start waited for the
reopen of every other open session of its agent: some 20 s for Claude on the test VM's 2,500,
and 32 s for Codex, where an idle thread that its app-server still held loaded took 2 s (since
#1794, only one that wasn't loaded for its session: §8.4). What a bot does after its reopens
(detached sessions, renames, the 🛑 of the gap) still waits until all of its own sessions have
had theirs, but not for another bot's. The reopen of a session that hasn't changed writes
nothing to the store (§6.1, issue #1788): each wrote its row again, a flush of the disk in the
event loop.
On `BackendUnavailable` the round stops, and the rest wait for the next
`BackendStatus(up=True)` as backend-down, not in `error`. A Codex request that fails as the
connection ends is one, whichever of its send and its answer meets the end first (#1794). A
backend that is up but refuses one session raises `SessionRefused` (Codex: a thread its
app-server had already loaded, with an unverified commit identity, §5.5, §8.6): only that
session goes to `error`, and the round continues. `!status` reopens a session in `error`, or a
backend-down one if its backend answers, and shows a refusal's reason (issue #306), as the
session's own line does when a message or a command meets the refusal (#1520); of any
other failure it shows the exception's class and `use !status to retry`. A failed reopen isn't
tried again until then, the next `BackendStatus(up=True)` or a restart of the bridge. A Codex thread that its app-server is closing is no failure: the session
opens, and its next turn waits for the close (§8.4, §8.6, #1646). A second restart of the
bridge while a thread opened so is still closing is refused (`SessionRefused`): the session is in
`error` until a `!status`, a reconnect of the backend or another restart after the close.

Until that step has opened a session in this process (at startup, or after
`BackendStatus(up=False)`), the commands that call the backend for it, `!model`,
`!effort` and `!stop`, wait as its messages do (§7.3): ⏳, and the same notice, which
an unmentioned one doesn't post (§4.6). Claude knew no such session, and the `!effort`
that woke a VM got "KeyError; use !status to retry" (issue #1089). They run once the
session is open, in the order they came, each after the messages sent before it have
begun their turn, unless a turn is running: those messages wait for it, and the command
doesn't. A message sent after one waits for it. Those of a message are kept in the store
(`deferred:<session>`), as held messages are (§7.5), so a restart keeps them, the 🛑
reaction's `!stop` excepted, and each runs at most once. A failed reopen leaves them waiting
under the notice, which then says what unblocks it, as for a held message; one held
without the notice (unmentioned, or beside a turn) gets it then. One that comes to a session
already in `error` gets that line below it, unmentioned or not, and the notice before it is
struck out: a failed reopen isn't tried again by itself, and ⏳ alone left the second command
without an answer (#1646). When the last has run
and no message waits under the notice, the notice is struck out as it showed, by an
ordinary edit within its gap (§4.9); so is one that a reopen finds nothing waiting under, as
after a restart that dropped the 🛑's `!stop`. The other commands answer at once: `!status` reopens
the session itself, and `!session` and `!usage` show what is recorded.

**Detached sessions.** Reattaching a live turn atomically creates the replacement turn row and
marks prior running copies `superseded`, with an end timestamp for the old binding. Recovery
queries backend state for detached sessions too: terminal summaries settle matching rows;
turns absent from the backend become interrupted, following the existing Claude orphan checks.
A Codex turn is looked for in the list of its thread's turns first (`lookup_session` with its ID,
§8.4), which loads and resumes nothing, so that it doesn't matter who holds the thread. One that has
ended gets the status that it ended with, however many turns came after it, as after an `!attach`
elsewhere, and its thread isn't opened; only one that the thread doesn't have becomes interrupted.
The thread's newest turn, listed `interrupted` without the time of its end (`completedAt`) while the
thread's status, read after the list, is `systemError`, may still run, as an error that Codex reports
beside a running turn sets that status until the thread's next turn or its unload: it isn't settled,
at a start neither. A turn that was really interrupted is listed with that time. The thread of one
that still runs is opened, as a session's own would be: its end is then heard, and an `!attach`
elsewhere finds the thread held by this connection (§8.7). The list is read once more after that
open, for a turn that ended in between; what the open itself reports, the two newest turns, settles
nothing.
A Codex row that says running holds off idle stop, and has a rollout with `if-idle` skip the VM
(§7.4.1). So the bridge looks again every ten minutes, for as long as it runs, at each detached
Codex session whose turn's row still says so: by that list alone, which opens and loads nothing and
starts no turn, and sends nothing where there is no such row (#1802). That settles a turn whose end
the bridge didn't hear: its recovery failed, as on an "overloaded" answer (§8.2), a refusal (§5.5;
#1794) or settings that can't be read (§6.1; #1628), or its session was detached once its reopen had
failed. The slot of a session detached in the same run of the bridge is freed with it. While an
`!attach` of the thread is in progress, by whichever bot, its rows are left to that. A look that
fails is logged, and the next one tries again; a turn that still runs stays as it is.
A Claude row that an error of its backend left running waits for the bridge's next start.
Live completion events also settle detached rows without actors. No messages are posted to detached
topics and no new turn is started; a later
terminal turn is not adopted into a detached binding. A session detached before or during the
start, with no actor, is never retried: `prepare_actors` makes it none, `retry_deliveries` skips
it, and a re-attach makes a new session, with a status message of its own. So at the start, a
turn of it whose answer was never delivered has its `completion:{turn}` and its other rows kept
for a retry deleted (§6.3; #1439), and keeps its state: `delivery_pending`, or `running` with
its `completion:` row, as a bridge stopped while it delivered the answer leaves it, which the
recovery above then settles. The undelivered answer is deleted, not delivered; it never was
before either. So is its status message's final edit held back for its gap (§4.9), which the
start would otherwise send to the detached topic, and the message's edit counts are forgotten,
as a settle forgets them. A settled turn of the session is swept the same way where its
summary's repeat is still held back, or where an earlier release left its `completion:` row
(#1439). A turn still `running` without the row is left to the recovery above. The sweep runs
in `prepare_actors`, after the start's card checks, and skips a session only while an actor of
it exists. So a session detached before the start, or by a card check at the start that finds
the card gone, is swept at that start. One detached while the bridge runs, or by a card check
at the start that moves it into an occupied topic (`verify_card` then makes it an actor), keeps
its rows until the next start.

**7.8.2 Event-queue loss or reconnect.** After re-registering:

1. Forget every confirmed card location: the card moves of the gap were lost with the queue. Confirm the cards of the sessions with work in flight, as at startup (§4.4, §7.1 step 5). Every other card is confirmed when something depends on it (§4.4).
2. Recover the pending creations (§7.2): create the sessions whose first prompt is still pending, before any later message is handled. If Zulip interrupts one again, this step is retried after the backoff below, without step 1 again.
3. Catch up the combined feed, as at startup (§7.8.1), with the same two-hour limit and notices.
4. Fetch the reactions on the status messages of running turns, and apply any 🛑 not yet applied.
5. Start the housekeeping in the background, as at startup (§7.1 step 7), and resume polling. The first poll does not block, and the answers Zulip refused are retried then (below), ahead of the housekeeping's requests (§4.10). The housekeeping confirms the cards of recent sessions and reconciles their topics. For each active session within the reconciliation window (§2), it fetches the messages in the topic after the highest `inbound.message_id` seen for that session (`GET /messages` with anchor, `num_after = 100`, and a narrow of channel and topic), through the poster's housekeeping lane (§4.10). It processes, in order, those not yet in `inbound` and no newer than the last message step 3 read (§7.8.1).

The catch-up starts after the newest message the listener handled, so a new topic or DM
sent while the queue was gone is answered, and nothing handled live (an owner's login
DMs, which are never claimed) is handled twice. A message in a topic moved during the gap
reaches its session through routing, which confirms the topic's cards first (§4.4). Zulip
drops a queue nobody polled for about ten minutes, so a longer outage always ends here
(end-to-end scenario 4). None of steps 1 to 4 costs a request for each session, so the
answers and the gap's messages do not wait on the number of sessions.

**Zulip unreachable.** On a transport error or a 5xx, the listener retries every second.
After a failure, its next poll does not block (`dont_block`), so it notices at once when
Zulip answers again. Then each answer that could not be posted is retried, as `!status`
would: the parts its first render kept that are left, then each later message not
recorded (§6.3). A turn whose stop was never confirmed is the exception: it still waits for
`!status` (§7.7). A session whose creation Zulip interrupted (§7.2) is created then too,
before the events of that poll are handled, so that a later message in its topic does not
start the session in its place. If Zulip interrupts it again, the poll's events wait.
Zulip answering polls while it fails the creation (a 5xx on the card, or a transport
error during the creation) is no new outage
(issue #534): the creation is retried, then those events, after 1 s, doubling to 60 s,
and nothing else is retried or refreshed meanwhile. Once it succeeds, the answers Zulip
refused meanwhile are retried once. Its message was already
claimed, so neither the retried poll nor the catch-up reads it again (e2e scenario 4 on
c114d64f, issue #532). A failed status refresh is logged and retried at the next tick; it
does not put the session in `error`. The listener logs the outage's start, the return of
Zulip, re-registration and the catch-up at INFO or WARNING, without message contents.

**7.8.3 Backend disconnect.** The backend owns reconnection. For example, when the Codex socket closes:

1. The backend emits `BackendStatus(up=False)`, then reconnects with exponential backoff: 1 s doubling to a 60 s cap, with jitter.
2. On reconnect it emits `BackendStatus(up=True)`. The core then calls `open_session` for every active session of that backend and reconciles as in §7.8.1.
3. Throughout the outage, the status messages of running turns show "backend reconnecting".

### 7.9 Settings and errors

**Settings.** `!model` and `!effort` call `backend.update_settings` before storing
anything. The backend validates without mutating its settings or the caller's
object on refusal, raising `InvalidSetting(field, value, valid, message="")`.
The core posts an escaped one-line explanation with valid choices (for example,
“Unknown model `banana`. Valid: …”), leaves the session state and stored settings
unchanged, and continues accepting turns. Successful updates return accepted
overrides, applied to the next turn; `None` remains the agent-default sentinel.
Changing the model clears an inherited effort the new model cannot support, with
a note in the reply. An explicitly invalid `!effort` is rejected instead.
At session creation, an unsupported effort inherited from backend or project
configuration is cleared once, with a warning, so the model default can run.
An explicit `!new --effort` remains a refusal; other setting errors are unchanged.
So is a model inherited from that configuration that the agent can't use (#1074):
it is cleared once, with a warning, and the agent's own default runs, which may
then clear the effort as above; an explicit `!new --model` is refused. Codex can't
use a model missing from its catalog; Claude, one the account can't use, as the
model check of §9.1 says, made at creation once per account and model in the
bridge process. Codex's check needs its catalog: when the catalog fails to load
(above), the session keeps the configured model, and `!model ""` recovers. A
session runs on its stored model and effort across restarts, `None` included: the
configured defaults are a new session's (§7.2 step 2; the effort, #1588).

A reset (`!model ""`, `!effort ""`) is also marked in the stored settings' `extra` (`reset`:
each field with the value it resolved to, or null where none is known) until a turn has run on
it, across restarts, since both agents resume a conversation on the model it last ran on
(#1588). On Claude only the model is marked, with null: a turn without `--effort` runs on the
agent's own. While it is marked, the session's turns, `!btw` and the check of the reset get
`--model default`, which passes over a `model` in the user's own Claude settings; a completed
turn that the model answered ends the mark. A failed or stopped one leaves it, and so does a
command that no model answers, such as `/compact`. A fork given no model takes the mark
along. Codex's next turn is sent the value the reset resolved to, or the catalog's default where
none could be read then, and ends the mark once it is accepted; while no catalog can be read, a
turn is sent no model, `!model` answers `default`, and the mark stays. A topic reset on a release
before the mark has none and keeps the model its conversation has, until it is reset again.
A Claude session with no model stored gets the same mark when Claude Code had another model answer
a turn (§9.4, issue #1941), with the name of the turn's own, which `--model` then gives in place of
`default`: without it, later turns would resume on the other. If the account can't use that
model any more, the turn that asks for it fails, as any does (above), and the mark then asks for
`default`.

For display, the synchronous `backend.effective_settings(session_id)` reports
known resolved values without I/O, or `None` when unknown. This is separate from
persisted overrides. No-argument commands and `!session` show a known resolved
default as e.g. `claude-opus-… (default)`; use bare `default` only when unknown.
An explicit override has no default suffix. A value that differs from the backend's
configured default for the field, which a new session is given and stores (§7.2 step 2),
has no suffix either: the answer names that default, whether the topic stores a value
(#1588) or not (#1529), without saying why they differ (a session from before the
default, a value set there, a configured model the agent refused at creation,
`!model ""`, a terminal), and names no command, since a bare one can reach the topic's
other agent too (§4.6), e.g.
``model: `gpt-6-astra` (the default for new topics is `gpt-6.3-astra`)``. The reply to a
command that sets or clears a value (`!model M`, `!model ""`, and `!effort` likewise)
shows the value without that note. For a stored value the note is given only where the
names tell the two apart. On Codex, whose models have one name each, the value shown is
compared, a terminal's change included. On Claude, a topic that stores the default as
configured has no note, whatever Claude Code resolves it to; else the model shown and
the default are compared where both are full `claude-…` names, one with its date
(`-20251001`) and one without counting as the same. Where either is an alias (`opus`),
the bridge can't tell which model it means today, and the value stands alone. Full names
count as written: a retired one that Claude Code runs as another model is its own, in the
configuration always, and in a topic until a turn or a model check in this bridge process
has resolved it. So after a restart such a topic's answer, like that of one that stores an
alias, can differ until its next turn. The default named is the configured one, also where
the agent would refuse it, or its effort, in a new session. Where the
configuration names no default for the field, or a project's `backend_defaults` names
one for the backend, there is no note, and a value the topic doesn't store keeps the
suffix: the channel's project isn't looked up for the answer. Core tolerates an absent
display hook during rollout; never treat the agent's self-report of effort as evidence.

Codex validates against all pages of `model/list` with `includeHidden=true`,
including each model's supported reasoning efforts. The bridge keeps that catalog
for 5 minutes, the life of Codex's own copy of OpenAI's models endpoint (0.157.1),
and reads it again when its copy is older, and before it refuses a model its copy
doesn't list (`!model`, `!new --model`), so that a model Codex lists while the bridge
runs is taken within about 5 minutes, and at once when named (issue #1061). Codex's own
copy may still lack a model released in its last 5 minutes. A new daemon connection
starts with no copy. A failed read keeps the connection's last good catalog, with a
warning, for a minute before an expired copy is read again, and a command tries one
read at most; with no good catalog, it logs a warning and accepts updates unvalidated,
as before. It must not block commands. Hidden models remain valid
when named explicitly.

**Errors.** A failed turn posts its answer so far, or "(no final message)", then the bridge's note (§4.9), whose words come from `ErrorInfo.kind` (`SessionActor.completion_text`, `presentation.failure`; decided per kind in DECISIONS, 2026-12-22, #1565). `<message>` is `ErrorInfo.message`, redacted and cut to 1000 characters:

| Kind | The note, for either agent |
|---|---|
| `usage_limit` | "Usage limit reached. Send your message again once the limit resets or is raised. If it applies to one model only, another may work (!model). !usage shows the limits the agent reports. The error: `<message>`" |
| `context_window` | "The conversation doesn't fit in the model's context window. Start a new topic; if the agent still answers here, send !handover first, to have it write down where the work stands. The error: `<message>`" |
| `network` | "This looks like a network error, or an error at the model's service. Send your message again in a minute. The error: `<message>`" |
| `auth` | The `!login` line of §4.6, and nothing of the message. After an answer it is a message of its own |
| `backend_unavailable` | `<message>` alone, without "(no final message)": it is zab's own retry advice (Claude's lost refresh race, §9.4). No Codex error has this kind |
| `sandbox`, `other` | `sandbox: <message>`, `other: <message>`; `(no message)` stands for a blank one |

- **The message follows "The error:"**, never "Claude said": it can be zab's own, such as "claude exited with code 1 without a result" or "Codex turn failed". Where the kind has advice, an empty one is left out, with those words.
- **No reset time is added.** `ErrorInfo.retry_after_s` is not shown: Claude's comes from a refused `rate_limit_event`, none of which is recorded, or from the error's text, and a Codex error has no field for one (`TurnError`: `message`, `codexErrorInfo`, `additionalDetails`, `misalignment`). The message may name one, and is shown as it is.
- **A usage limit can be a spend limit** (Codex's `apiKeySpendLimitExceeded`, `projectSpendLimitExceeded`, `organizationSpendLimitExceeded` and `gatewaySpendLimitExceeded`, §8.5, #1521, #1939; Claude's "You've hit your monthly spend limit."), so the advice promises neither a reset nor that another model helps.
- **The 1M context without usage credits is `other`**, not a usage limit: Claude Code's sentence says how to go on (#1565).
- **A side question's failure** (§7.13) is refused in the same words (`presentation.side_failure`): "Claude couldn't answer. " and the note's text for the first three kinds, "Claude couldn't answer (`<kind>`): `<message>`" for `sandbox` and `other` ("Codex" for Codex), the message being the error's first line, cut to 300 characters. `auth` and `backend_unavailable` are as for a turn.
- **The bridge doesn't send a failed turn's message again itself.** (Claude's lost refresh race is retried before the turn counts as failed, §9.4.)

### 7.10 Concurrency

- At most `max_concurrent_turns` turns run at once per backend.
- An extra turn is held with ⏳, and its status message reads "waiting for a free slot".
- A turn started in a terminal takes no slot, unless a reopen takes it up (§7.8.1) or a message of its session waits for one when it starts: the slot that comes is then the turn's until it ends, and the message waits again. A `!detach` leaves the turn its slot, or its wait for one; a stop that is then not confirmed in 30 s (§7.7) gives it back (#1442).
- A per-session lock ensures a session never runs two turns at once.
- **The workshop VMs allow 10 per backend** (#919; 4 from Oct 9, 2 before), so 20 turns on an
  m7a.2xlarge: 8 vCPUs and 32 GiB (D23), with a 5 GiB swap file (8 GiB on VMs launched before
  #997; `workshop/ami/README.md`, "The image's footprint").
  At 4, an agent's fifth turn waited, and participants were held by ⏳. The other defaults stay:
  3 in the schema, for a personal machine that does other work, and 2 from `zab init --profile
  workshop`, which doesn't know the machine's size (§5.3). Why 10 fits the fleet's VMs:
  - **What a turn costs.** A Claude turn is one `claude` process with its MCP servers, started
    for the turn and ended with it (§9.1). A Codex turn is a share of the one Codex daemon
    (§8.1); each thread it has loaded keeps a `lean-lsp-mcp` child, about 54 MB of anonymous
    memory, whether a turn runs or not (DECISIONS, 2026-10-25), so the limit doesn't change
    Codex's standing memory. A turn that waits on the model, the common case, uses almost no
    CPU: the inference runs on the provider's servers. One `claude` process of Claude Code
    2.1.311 held at most 199 MB of anonymous memory during its turns on the test VM (DECISIONS,
    2026-12-24).
  - **What the limit doesn't bound:** a turn's own commands. One turn can keep all 8 vCPUs busy
    at any limit. Heavy computation belongs in background jobs (`zab job`, §7.14), which have
    a per-VM limit and a memory cap of their own.
  - **The margin is memory.** A turn that uses Lean through `lean-lsp-mcp` starts a Lean
    server (§7.12). What it holds goes by how much of Mathlib the open
    file imports, hardly by what the file proves: with `import Mathlib`, 1.73 GB of anonymous
    memory, 1.19 GB of it in `lean --server` and 0.46 GB in its one `lean --worker`; with one
    part of Mathlib, 1.45 GB, the worker 0.19 GB (DECISIONS, 2026-12-24). A server runs one
    worker per open file, so a second one open adds as much again as the first one's worker.
    Claude's servers end with their turn, so the limit bounds how many there are; Codex's stay
    with their thread whatever the limit, until the reaper stops them idle (§7.12). 20 turns of
    both agents, all in Lean with one file open, hold 29 to 35 GB, the 10 Claude turns half of
    it. The Codex
    threads' `lean-lsp-mcp` children come on top, one per loaded thread (3.6 GB after a boot in
    the measurement of 2026-10-25: 68 of about 54 MB). Together that is already about the VM's
    usable memory, 30.65 GiB (`MemTotal`), before the `claude` processes, so such a peak runs
    into the swap. It needs every turn in Lean at once; 10 was chosen for the common case, turns
    that wait on the model (#919). `!status` shows the memory, and a VM under strain (ORGANIZERS
    §3.6).
  - **The swap holds most of that peak, not all of it** (#997; DECISIONS, 2026-11-08). A VM had
    5,290 MiB (5.5 GB) in use (`free -m`) after a boot and one Codex turn, that turn's Lean tree
    stopped (2026-10-25 again), likely with the 3.6 GB of Codex's `lean-lsp-mcp` children, which
    it recorded right after boot. On top of that come the 10 Claude turns' own `lean-lsp-mcp`,
    about 0.6 GB (Claude's MCP servers end with the turn); 10 `claude` processes, 2.0 GB, each at
    the most that was measured; and 20 Lean servers. That rough sum, of `free -m`'s "used" and
    the processes' anonymous memory, before any page cache for the `.olean` files that the
    servers map, stands against 32.9 GB of RAM and the 5 GiB (5.37 GB) swap file, 38.3 GB:
    - **with one part of Mathlib in each file, 37.1 GB:** it fits, with 1.1 GB to spare;
    - **with `import Mathlib` in each, 42.7 GB:** 4.4 GB more than there is. 17 such servers fit
      beside the rest, and with a swap file of 8 GiB it would be 19, so the size stays: more than
      17 of 20 turns in Lean at once, each with the whole of Mathlib, isn't what it is for.

    Codex's idle Lean servers, kept beyond its running turns (up to 30 minutes, §7.12), and a
    second file open count on top. Past the limit the kernel's OOM killer is weighted to take a
    background job first, if one runs (§7.14, §13.3), then the largest process, a Lean server or
    a `claude`, whose turn sees it killed, while the bridge's units go on (§13.3). The swap's
    size doesn't change the bill, which is the volume's provisioned size; it takes headroom on the
    volume.

### 7.11 Forking a session (`!fork`, issue #202)

`!fork [--name NAME] prompt` runs a side task in parallel without steering the topic's running turn: a fork is a separate session, in a separate topic and worktree, whose conversation is a copy of this one.

- **Who and where.** The usual command rules (§4.5, §4.6): an allowed sender, and a mention in a multi-party channel. In a DM the bot answers that `!fork` works in a topic with a session; in a topic where it has no session, that a prompt starts one. The options are `--name NAME` or `--name=NAME`, and `--`; anything else starts the prompt (a Markdown list, `-1 …`). No prompt, a session in `error`, and a backend without `capabilities.fork` are refused with one ⚠️ line, as is a session with no completed turn yet (the backend's reason, §8.8).
- **A session still reopening.** A `!fork` for a session not reopened yet (the message that woke the VM, replayed before the backend is up; or one sent while the backend is down) waits: it is kept in the store (`pending_forks:<bot>`), ⏳ goes on the message, and it runs once the session has reopened: after the reopen of that backend's sessions (`Runtime.finish_recovery`), and after any other reopen (a card back in a private channel, an actor restored, `!status`). It runs once: its row's transaction, or its failure, removes it, and the waiting forks run one at a time. One whose session is still closed waits for its reopen; one whose sender can't be checked (a failed user refresh) waits too. One whose sender a refresh no longer allows is dropped, and so is one whose channel Zulip refuses (4xx), with a ⚠️ in its topic where that can still be posted. When it runs, it joins another bot's fork of the same message (below) if that fork's session is still in its topic and its worktree still exists; its agent then starts from the fork's files as they are when it runs, which may hold the other agent's first turn. Otherwise it makes its own.
- **The topic.** `<topic> ⑂ NAME`, or `<topic> ⑂ n` with the smallest n ≥ 1 that no session of any bot has had in this channel, compared without case as Zulip does; a resolved topic's "✔ " is dropped. It fits `max_topic_length`: the label takes at most half, then the parent's part is shortened with "…". A `--name` whose topic is taken is refused. When several of the VM's bots get one `!fork` message (no mention in a single-human channel, or a mention of each, §4.5), they fork into one topic, the first's (#712, "One message, one fork topic", below).
- **Creation**, in the bot's message handler as for `!new`, one fork at a time per channel, holding the fork topic's creation lock (the one `!new` takes there) until step 5, and the bot's own creation lock with it (#712): a session another bot starts in that topic meanwhile waits, then joins the fork's worktree; a message to this bot there, which can come while a fork that waited runs beside the bot's listener, waits too, then reaches the fork; and a fork whose topic a session took first is refused.
  1. `WorkspaceManager.fork_base(<parent workspace>, "<parent session id>/<!fork message id>")`: the parent's files as they stand, uncommitted changes included, on a commit whose parent is the parent's HEAD (§8.8, §10.1).
  2. `prepare(<project>, "worktree", <fork topic>, <parent's subdir>, base_commit=…)`, where the project is the checkout the parent's worktree belongs to: the fork's worktree goes beside the parent's, even when the parent is in `shared` mode; then the start snapshot (§10.5).
  3. `backend.fork_session(<parent>, spec)`: `spec.settings` are the parent's persisted settings (model, effort, approval, sandbox, account) without its native bookkeeping, laid by the backend over the parent's effective ones (§8.8); a fresh context prompt (Appendix A.1), commit identity and bot.
  4. The card in the fork topic, `**zab session** · ⑂ Forked from #channel > topic, …`, linking back.
  5. In one transaction: the session row with `parent_session_id`, the `!fork` message's prompt as its pending first delivery, and the message's `inbound` record bound to it. The fork's actor delivers the prompt like any first message (§7.3): it waits for a turn slot (§7.10), and the 👀 or ⏳ goes on the `!fork` message.
  6. `⑂ forked to #channel > <fork topic>` in the parent topic (best effort; peer context leaves it out).

  A failure before step 5 removes the new worktree and posts one ⚠️ line in the parent topic; the `!fork` message is not retried, so the user sends it again.
- **One message, one fork topic (#712).** The bots of one bridge process create their forks one at a time (the channel's fork lock). The first to fork a `!fork` message makes its topic and worktree as above, and step 5's transaction also records its session as that message's fork (`fork_of_message:<message id>`). Each later bot that forks that message joins it, while that session is live (not detached or read-only) in the channel, its worktree still exists, and the joining bot has no session in its topic: holding that topic's creation lock, and its own as above, it forks its own session into that topic, in that worktree (`topic_worktree`, §10.1, with its own parent's subdirectory), the way a session another bot starts in a fork topic joins it. It takes no `fork_base` and prepares nothing, and a failure leaves the worktree, which is the first's. With `--name` it joins the named topic too. Its card says that it works in the files and on the branch of the topic's other agent; the parent topic gets one `⑂ forked to` line, the first's. Each fork's row has its own bot's session as its parent, so each fork's first answer is reported to its own parent (Report back): two lines when both agents answer. Otherwise the later bot makes a topic of its own, as above, and a `--name` taken by another message's fork, or by any other session, is refused. A bot that can't fork (no completed turn, a session in `error`, no `capabilities.fork`) posts its one ⚠️ line and the other forks alone; when the first fails before its row exists, the next one makes the topic. A mention forks only the bots it names. Bots of different bridge processes share no store, and each forks alone.
- **Afterwards** the fork topic is an ordinary topic: follow-ups, `!stop`, `!diff` (since the fork started; for a fork that joined another bot's, since it joined, its start snapshot, so a joiner that waited leaves out the other agent's first turn), `!model` and `!effort` (for the fork only), `!handover`. The other bot, mentioned there, works in the fork's worktree (§10.1), even where new topics default to `shared`. So does it after a follow-up without a mention in a single-human channel, which under the rule `all` goes to both bots there as everywhere (§4.5, #713): after a fork of one agent, that follow-up brings the other agent into the fork topic, in a new session, without the parent conversation (it gets the topic's context since the fork, as peer context). Under `last` (#878), the fork topic's record starts with the bots that forked, so that follow-up stays with the forked agent. An unmentioned `!fork` in a topic with both bots' sessions forks both, into one topic (above). The fork's work comes back by merging its branch into the parent's.
- **Report back.** When the fork's first turn has ended and its answer is posted, once per fork:
  - if a bridge restart ends a Claude fork's first turn, no answer is posted, so the fork's next turn is the one reported; a Codex turn usually survives the restart and is reported when it ends, with its answer if it ended meanwhile, and one the app-server lost is reported as interrupted, with zab's warning "stored turn no longer active" as its answer;
  - the parent topic gets one line: ⑂, the fork topic as code, "answered" (or the turn's status), and a link to the answer, posted at a confirmed card location (§4.4);
  - the parent's next input (a turn or a steer) carries that answer in an untrusted-context block beside the peer context (§4.5): one JSON line per fork (its topic, branch, status, link and answer), then `[End of fork answers]`. It is passed on once, when the input carrying it is accepted; a rejected start or steer keeps it.
  - Sizes: a fork's line is at most 8000 characters, encoded. The answers share a budget of 16000 characters of lines: an answer cut to fit is marked `"truncated": true`, and its link leads to the rest; each fork past the budget gets a short line with its topic, branch, status and link only (about 200 characters), so the block exceeds 16000 by that much per such fork. U+2028, U+2029 and U+0085 are escaped, here and in peer context's lines, as JSON escapes a newline.
  - A detached or read-only parent gets neither. Peer context leaves both fork lines out.
- **The parent is only read:** its session, its transcript or thread, its worktree and branch, and its running turn, which completes as it would have.

### 7.12 Idle Lean servers (issue #249)

A Lean tool call through `lean-lsp-mcp` starts a **Lean server**: one `lake serve`, its
`lean --server`, and one `lean --worker` per open file. With Mathlib an idle one holds 1.45
to 1.73 GB of anonymous memory with one file open (§7.10); the rest of its RSS is the mapped
`.olean` files, shared and reclaimable (measured on the test VM: DECISIONS, 2026-10-25 and
2026-12-24). Claude's servers exit with its turn. The Codex
app-server starts one `lean-lsp-mcp` per loaded thread and keeps it while the thread stays
loaded, with its servers, so they pile up during a long stretch of work. The bridge stops them:

- **Where.** One task per bridge process (`Runtime`), as the bridge's user, every 60 s, when
  `[lean] reap_idle_minutes` is above 0 (default 30), a Codex backend is configured and `/proc`
  exists. It reads `/proc/<pid>/stat` (parent, start time, CPU time), `cmdline`, `status` (the
  owner, `RssAnon`) and `cwd`.
- **What.** A tree: a `lake serve` (argv[0]'s basename `lake`, then `serve`; the toolchain runs
  by absolute path) whose parents reach a `codex app-server` through a `lean-lsp-mcp`, with no
  Claude process among them, and every process under it. In any working directory: the topic
  worktrees, `~/lean/workspace` and the rest. Each thread has its own `lean-lsp-mcp`, so a tree
  belongs to exactly one thread.
- **Never.** `lean-lsp-mcp` itself (its thread's Lean tools need it), a `lake build` or
  `lake env lean` (neither is a `lake serve`), anything under Claude, another user's process,
  and a tree with any process under its `lake serve` other than `lean --server` and
  `lean --worker`, which is logged once and left alone whole.
- **Idle.** No process joined or left the tree, and at every pass of the last
  `reap_idle_minutes` their summed CPU time (utime, stime and the children's) grew by less than
  an allowance: `IDLE_TICKS_PER_PROCESS`, 4 clock ticks (0.04 s) a minute for each process of
  the tree, at least `IDLE_TICKS_MIN`, 10 (0.1 s), pro rata. A pass that gained nothing is never
  busy. A busy pass starts the window again, and so does a bridge restart. Idle trees are not
  still: on the test VM they gained about 1 tick a minute per process, a 3-process tree about 1
  and a 5-process tree about 3.5, so a rule of no tick at all reaped none (live checks of #635,
  Oct 25); the allowance is about 4 times that. A first `lean_diagnostic_messages` on a file
  cost about 2,000 ticks, one more `example` re-checked in an open file about 2. So the
  lightest calls look idle, and their server can be stopped while a thread still uses it: its
  next call starts a fresh one, which re-elaborates the open file (10 to 20 s for a small
  file).
- **Stopping.** The tree is read again just before: if a process joined or left, or it gained
  any CPU time since the pass's scan, tens of milliseconds earlier, it is busy and kept.
  Each process then gets SIGTERM, the `lake serve` first, and after 5 s whatever is left gets
  SIGKILL. Before each signal its PID is pinned with a pidfd, and its start time and argv are
  read again: a PID that names another process by then gets nothing, and the signal goes
  through the pidfd. Without a pidfd (no file descriptor left, a kernel before 5.3) nothing is
  sent, and a warning is logged: a plain `kill` after the check could reach the PID's next
  owner. A Python built without `os.pidfd_open` (uv's standalone builds) makes the system
  calls through libc. Stopping only `lake serve` would leave the rest running, orphaned, with
  the memory.
- **Afterwards.** The thread's `lean-lsp-mcp` stays, and its next Lean tool call starts a fresh
  server, and the call succeeds (verified: DECISIONS, 2026-10-25): about 10 s for `import
  Mathlib` once the boot's read of Mathlib is done.
- **The log.** One line per tree stopped, `event="lean_reaped"`: the time idle and the CPU
  time used in it, the working
  directory, the PIDs signalled by kind (`lake serve 4142, lean --server 4191, lean --worker
  4199`), the anonymous memory freed, and how many needed SIGKILL. Not the RSS: it is mostly
  the shared `.olean` mappings, which a sum over processes counts once per process.

`!restart codex` (§4.6) still frees every server at once, at the cost of running Codex turns.

### 7.13 Side questions (`!btw`, issue #716)

`!btw question` asks the topic's agent something about the conversation, as Claude Code's
interactive `/btw` does: answered from what the conversation already holds, without tools, while a
running turn goes on, and kept out of every history.

- **Who and where.** The usual command rules (§4.5, §4.6): an allowed sender, the agents the
  message addresses, and a mention in a multi-party channel. Each addressed agent with a session
  in the topic answers about its own conversation; an unmentioned `!btw` reaches all of the VM's
  bots, and one without a session there stays quiet, as for any command. In a DM (a typed
  address, `@claude !btw`, too) the bot answers that `!btw` works in a topic with a session; in
  a topic where no bot has one, one bot answers that a prompt starts one (the reply of rule 7,
  from its lead bot when unmentioned). Refused with one ⚠️ line (§4.9): no question, a backend
  without `capabilities.side_question`, a session in `error`, and a session with no completed
  turn yet (the backend's reason). A session still reopening (the message that woke the VM,
  replayed before its backend is up) is waited for, up to 120 s, then refused like one in
  `error`.
- **Beside the session, never through it.** It runs as a task of the bot's bridge, not in the
  session's actor: the bot handles its other messages meanwhile, `!stop` among them. It takes no
  turn slot (§7.10), creates no session, turn, branch or snapshot, and sends nothing to a running
  turn. One side question per session at a time: a second waits for the first, with ⏳ on its
  message. 👀 goes on the message when its answer starts. The backend has 120 s; then it stops what
  it started, and the bridge posts one ⚠️ line, as for any failure. A bridge restart drops a side
  question in flight; it is not replayed. Its message is taken in (`inbound` disposition
  `side_question`, its time when the answer starts), so idle stop (§0.1; `zab status`, §13.1)
  counts it as activity and the VM doesn't power off in the middle of a side answer.
- **What it sees and can do.** `Backend.side_question(native_id, question, timeout_s)` answers from
  a throwaway copy of the conversation: at least through the last ended turn, and the running
  turn's progress where the backend can include it safely. Nothing it does enters the session's
  history, its settings or the workspace. No tools where the backend can drop them, else the
  narrowest sandbox, and never an approval. Codex: §8.10; Claude: §9.10.
- **The answer** is posted in the topic, rendered as a final answer is (§11: links, uploads, math,
  splitting), but with no turn behind it: no snapshot (§10.7) and no turn files (§11.3). Every part
  starts with `💬 [btw](<link to the !btw message>):`; one taking at least 60 s mentions its asker
  there (`💬 [btw](…) @**Name|id**:`), whatever `mention_after_s` says (§4.8), and a faster one never
  does: a side question can't run longer than its 120 s, the setting's default. It is never a card.
- **Out of every history.** Peer context (§4.5) and `zab history` (§5.6) leave out every side
  question, whoever asked it and however addressed (after its leading mentions, typed `@claude`
  and `@codex` included) or typed (`!Btw`, `` `!btw …` ``, any code span that `as_command`
  reads as one, §4.6), and every part of an answer (its marker). A side question is read as
  the routers read a command (`peer_context.side_message`, for both): its leading addresses
  off, the organization's bots' completed mentions (`bot_address`, from `GET users`) and typed
  `@claude`/`@codex`, then `btw.is_btw(as_command(…))`. A person's mention is no address, so
  `@**Bob** !btw …` is a prompt, as every bridge runs it. That is what the owner's bridge runs
  as a side question, and another participant's too, to their own bots or unaddressed, which no
  bridge of the VM runs (nor, unaddressed, any bridge: a channel with other people needs a
  mention). Where the bots aren't known (`zab history` when `GET users` fails), any completed
  mention counts as an address. A side answer is no turn, so a fork's report (§7.11) never
  carries one.
- **Earlier side questions** are not replayed: each is answered alone, unlike `/btw`, which shows
  the newest 20. Turning a side answer into a fork (`/btw`'s `f`) is `!fork`'s job.

### 7.14 Background jobs (issue #655)

A turn ends when the agent sends its final answer, and what it left running in the background
holds the turn, stops, or runs on unreported: Claude Code 2.1.311's `-p` holds the turn open while
a background command of the main thread runs, until it ends or reaches its background time limit (its `timeout`,
at most 2 hours, else 600 s with steering off and 30 minutes with it on), and reports either to the agent
in a loop of its own; with steering on (§9.7, the default) the bridge takes messages into the
turn meanwhile (2.1.283 stopped the command within seconds). A command a sub-agent started is
not held: the CLI stops it about 5 s after stdin closes, with no loop to tell the agent. With
steering on, the bridge closes stdin at the last answer's `result`, so that is about 5 s after the
last answer (`subagent_background_quick`, recorded on 2.1.311; §9.7). With steering off, where
stdin is closed from the start, this case isn't recorded. The bridge kills the turn's process group
5 s after the CLI exits (§9.6); a Codex exec
command may run on until its thread unloads, and nothing reports its end (DECISIONS, 2026-10-07
and 2026-11-05). So an agent that waits on a
long computation stays in its turn and polls it, and a message sent meanwhile waits for its next
step (#653). A **background job** is a command that outlives its turn, supervised by zab: the
agent starts it with `zab job start` and ends its turn; `!status` and `!vm` list it; when it ends,
zab posts in the topic and, for a job that ran 2 minutes or more, starts a turn for the agent to
report on it (D44, D45).

**Starting one.** The agent runs, as any command:

```sh
zab job start --name rank-search -- python3 -u search.py --bound 1e7
zab job start --name build --no-report -- lake build
zab job start --name check --report -- lake env lean Check.lean   # a report turn however short
zab job list [--all]        # this session's jobs; --all: the machine's
zab job status NAME         # state, times, exit status, the log's path and its last 20 lines
zab job log NAME [-n N]     # the log's last N lines (default 100)
zab job stop NAME
```

- **The name** matches `^[a-z0-9][a-z0-9-]{0,31}$`, isn't `jobs` (`!stop jobs`, below), and is
  unique among the session's running jobs; `status`, `log` and `stop` take the session's newest
  job of that name. The session is `ZAB_SESSION` (§5.6); the jobs started without it share one.
- **The command** is everything after `--`: an argument list, run without a shell. A pipeline is
  the agent's own `bash -c '…'`, as in any of its tool calls. Its stdin is `/dev/null`, so a
  `gp`, GAP or Magma left at its prompt gets EOF instead of waiting (D34); its working directory
  is the caller's; its environment is the caller's, less the API-key and nesting variables that
  Claude's turns drop (§9.1; `SCRUBBED_ENV` and `NESTING_ENV` in `zab.backends.claude`) and any
  whose name contains `TOKEN`, `SECRET`, `KEY` or `PASSWORD`, ignoring case.
- **No sudo inside a job:** its unit has `NoNewPrivileges=yes` (below), so `sudo` and every other
  setuid program fail in it. The agent installs what a job needs before `zab job start`.
- **What `start` prints:** the name, the log's path and the limits, then, for a job attached to
  a topic (below), "zab will post in this topic when it ends and, if it ran 2 min or more, start
  a turn for you to report on it; a shorter job's report waits for the next message in this
  topic. You can end your turn now." (the threshold as `[jobs] report_min_minutes` sets it; with
  `--report`, or a threshold of 0: "zab will post in this topic when it ends and start a turn
  for you to report on it. You can end your turn now."; with no report turn at all: "zab will
  post in this topic when it ends."). It waits 3 s first, so that a command that fails at once
  (a typo, a missing file) is reported there, with its exit status and the log's end, and
  `start` exits 1; the job then
  counts as `seen` (below). Whether the job is attached, `start` decides once, by the rule of
  *Which topic it belongs to* (below), reading the bridge's store read-only as `zab status` does,
  and records it in `job.json`; for a job that isn't, it promises nothing and prints "This job is
  unattached (…): nothing will be posted about it, and no turn will start.", and starts it all
  the same.
- **It refuses** in one line, exits 2 and starts nothing: inside a background job ("zab job start
  can't run inside a background job: start the next one from a turn."), which it reads from its
  own `/proc/self/cgroup`, a path under `zab-jobs.slice`, not from an environment variable that a
  job could unset (a job would have to move its own processes out of the slice on purpose); when
  `[jobs] max_running` jobs already run on the machine (below), when the filesystem of
  `<state_dir>` or of the working directory is 90% full or more, for a name that is invalid or
  already running in the session, when `max_running` is 0 (jobs off), where it can't write
  `<state_dir>/jobs/`, and where no systemd user manager answers `systemd-run --user` (not Linux;
  a user without lingering). The count and the start run under one file lock,
  `<state_dir>/jobs/.lock`.
- **Codex's sandbox.** Jobs are tested only under `danger-full-access`, which the workshop VMs
  use (§5.3). Under `workspace-write`, a personal config's default, which allows writes in the
  workspace only, `zab job start` may be refused or may not reach the user manager: untested
  (#655 V5).
- **Its config** is the bridge's (§5.1): `state_dir` and `[jobs]`. It sets
  `XDG_RUNTIME_DIR=/run/user/<uid>` when the caller's environment lacks it, so it works from a
  Codex exec session whatever Codex's environment policy passes: `systemd-run --user` works
  without `DBUS_SESSION_BUS_ADDRESS`, but not without both ("Failed to connect to bus: No medium
  found"). Both agents' turns had both on the test VM (#655 V1).

**Where it runs.** A transient service of the user's systemd manager, started with an argument
list built only from values zab makes itself:

```sh
systemd-run --user --unit=zab-job-<id> --slice=zab-jobs.slice --collect --quiet \
  --property=RuntimeMaxSec=<max_hours × 3600> --property=OOMScoreAdjust=500 \
  --property=Nice=10 --property=NoNewPrivileges=yes --property=TimeoutStopSec=15 \
  --property=MemoryAccounting=yes --property=CPUAccounting=yes \
  --property="ExecStopPost=<zab> job _ended <dir>" -- <zab> job _exec <dir>
```

`<id>` is 12 random hex digits, `<zab>` zab's own executable, by absolute path, and `<dir>` the
job's directory, `<state_dir>/jobs/<id>`, resolved to an absolute path by `start`. Both helpers
get `<dir>` on their command lines, as an argument and never in a shell string, and never read
the config to find it: a service of the user manager doesn't inherit its caller's environment,
so a `ZAB_CONFIG` that chose another `state_dir` wouldn't reach them, and a config changed during
the job can't move it. systemd parses `ExecStopPost=` itself (word splitting, `$` and `%`
expansion), so `start` refuses a `<dir>` of other characters than letters, digits and `._/+-`.

- **A service, not a scope.** A scope keeps its caller as the parent: the turn's shell, in the
  turn's process group and in the bridge's or the Codex daemon's cgroup. The user manager forks a
  service, outside all of them, so it survives the turn's end, the bridge's 5 s grace, `-p`'s
  wind-down, `!stop`, a bridge restart and `!restart codex`. On the test VM (#655 V1, V4, V5),
  from a Claude turn's `Bash` and from a Codex exec session alike, `systemd-run` returned in
  about 10 ms, the unit ran outside the turn's cgroup, process group and session, and it ran on
  after the turn, a restart of `zab.service` and one of the Codex daemon, with no background note
  in Claude's answer. Its cgroup holds everything it spawns, `setsid` children included, so
  stopping the unit stops the whole job, which killing a process group can't promise.
- **`zab job _exec <dir>`** reads `<dir>/job.json`, changes to the job's working directory, sets
  its environment, runs its argument list with no shell, copies stdout and stderr to the log, up
  to 1 GiB (then one line saying that the rest was dropped), and exits with the job's status. The
  agent's arguments, working directory and environment never reach systemd, which can expand
  `$VAR` in a command line. A stop's SIGTERM, which systemd sends to every process of the unit,
  reaches the job once: `_exec` takes no action on it and waits for the job. One that comes
  while `_exec` starts the job, before the job's own program runs, ends the job there, and it
  never runs (#1020).
- **`zab job _ended <dir>`** runs as `ExecStopPost`, however the job ended, and writes
  `<dir>/ended.json`: systemd's `$SERVICE_RESULT`, `$EXIT_CODE` and `$EXIT_STATUS`, the boot id, the
  user manager's state (`systemctl --user is-system-running`, an argument list), and a copy of
  `stopped.json` where there is one, so that the watcher reads one file. What systemd 255 gives
  (`EXIT_CODE`/`EXIT_STATUS`/`SERVICE_RESULT`, #655 V3), and what the end post says:
  - `exited`/0/`success`: finished, exit 0. `exited`/N/`exit-code`: failed, exit N;
  - `killed`/SIG/`signal`: killed by that signal;
  - `killed`/TERM/`timeout`: the cap, `max_hours`;
  - `killed`/KILL/`oom-kill`: out of memory, with the slice's `MemorySwapMax=0` (below);
  - a stop: `killed`/TERM/`success`, or `killed`/KILL/`timeout` for one that ignored SIGTERM for
    `TimeoutStopSec` (15 s: `zab job stop`, `!stop NAME` and the cap each give a job that long
    between SIGTERM and SIGKILL), which reads like the cap. Only `stopped.json` tells them apart, so whoever
    stops a job writes it before asking systemd (`!stop NAME`, `zab job stop`; below). A stop
    without it (a `systemctl --user stop` typed by hand) is "was killed by signal SIGTERM";
  - an end while the manager is `stopping`, a VM stop or reboot shutting the manager down
    cleanly: the job is `lost`, as one with no `ended.json` is (*Restarts, wakes and boots*). On
    an EC2 stop of the test VM, a job's `ExecStopPost` ran during the shutdown, in the boot being
    stopped, and saw the manager `stopping`, the job ending `killed`/TERM/`success` (#655 V3).
- **The slice** `zab-jobs.slice` holds every job (§13.3). All of them together get at most
  `[jobs] max_memory_percent` of the memory and no swap (`MemorySwapMax=0`), `CPUWeight=50` and
  4096 tasks. With `OOMScoreAdjust=500` the kernel is weighted to kill a job before the bridge,
  an agent or a Lean server (§13.3); with `Nice=10` and the weight, the bridge and the agents
  stay responsive while jobs keep every CPU busy.
- **As the bridge's user**, with no new privilege: only the user manager is involved, with no
  sudo, no system unit and `NoNewPrivileges=yes`. On the workshop VMs `agent` already has
  passwordless sudo (D22), and zab adds nothing to it. Lingering, which `zab service install`
  turns on (§13.1), keeps the manager running without a login.

**What zab keeps.** A directory per job, `<state_dir>/jobs/<id>/`, mode 0700, holding:

- `job.json`, mode 0600, `schema: 1`: the id, the name, the bot (`ZAB_BOT`), the session
  (`ZAB_SESSION`), `attached` (the session's id when `start` attached the job, else null; below),
  the argument list, the directory, the environment, the start time, the boot id, `report`,
  `report_after_s` (the shortest run with a report turn of its own, in seconds: `[jobs]
  report_min_minutes` at the start, 0 with `--report`; 120 in a record written before #1097) and
  `max_hours`. A rollout during a job leaves it the old install's `_exec`, and
  its `_ended` comes from the new one, which reads the file by its `schema`;
- `output.log`;
- `stopped.json` (who: `!stop` or the agent; and when), written before a person (`!stop NAME`,
  `!stop jobs`) or the agent (`zab job stop`) asks systemd to stop the job, and removed again if
  the stop fails or the unit wasn't running;
- `ended.json`, once it has ended (above);
- `seen`, once `zab job status`, `log` or `list` showed the agent that it had ended (below).

The bridge deletes a job's directory 14 days after the job ended. The agents' instructions tell
them to copy results into the repository.

**Which topic it belongs to.** A job is **attached** when, at its start, `ZAB_SESSION` names a
session of `ZAB_BOT`'s bot in the bridge's store, not detached, with a turn running. `start`
decides it, and records the session's id in `job.json` (`attached`). The attachment holds for the
job's life: the watcher takes the record after checking that the session is that bot's and that
a turn of it was running at the job's start, and a `!detach` meanwhile changes only the report
turn (below), never the end post, which goes to the session's topic, at its card's location.
Otherwise the job is **unattached**: it runs and DM `!vm` lists it, but nothing is posted about
it and no turn starts. That covers a `zab job start` typed in a terminal,
one from a terminal client's turn on a bridged Codex thread (§8.6), a Codex thread loaded before
the upgrade, which runs without `ZAB_SESSION`, and one reopened for another session, which keeps
the old value (§5.6). The store records the jobs the bridge has seen (`jobs`, §6.2).

**A job's first seconds.** Until the watcher's next pass makes a job's row (up to 10 s), topic
`!status` and `!stop` (`!stop NAME`, `!stop jobs`, and the line `!stop` adds) take a job from
`job.json`'s `attached` and its running unit (`list-units`), each job once, so that it is never
"not running" just after it started; the store gets its row from the pass, which reads a stop
made meanwhile as a stop. The watcher alone decides the end post (above).

**How `!status` and `!vm` list them.**

- **Topic `!status`** adds the session's jobs running or ended in the last 24 hours: the newest
  10 running ones, then the newest 10 ended ones, each with a last line for the rest, so that a
  busy day still fits one message. A job's name is written as `zab job start` takes it, or else
  as a safe code span (`presentation.code`):
  ```text
  ⚙️ Job `rank-search` · running since <time:2026-11-21T14:02:00Z> · log `/home/agent/.local/state/zab/jobs/3f9c2a7b1d4e/output.log`
  ⚙️ Job `build` · finished: exit 0 after 41 min · ended <time:2026-11-21T13:20:00Z>
  … and 12 more ended in the last 24 hours
  ```
- **Topic `!vm`** counts the machine's running jobs in its status line, after the turns: "1 turn
  running · 2 jobs running · up 2 hours · …" (§13.5).
- **DM `!vm`**, where the bridge answers it, lists the machine's running jobs after its
  processes: each one's name, its topic as a link ("no topic" for an unattached one), its start
  and its memory (the unit's `MemoryCurrent`). Never a command line, as in channel replies. Where
  the sentinel answers DM `!vm` (§13.5), as on the workshop VMs, it lists them too, with their
  start and memory but without topics, which are in the bridge's store: it reads them from the
  job directories and systemd, so that it works with the bridge down.
- **DM `!status`** gives each bot's count of running jobs, its unattached ones included.

**When a job ends.**

1. **Detection.** A watcher, one task per bridge process (`Runtime`) like the Lean reaper
   (§7.12), reads `<state_dir>/jobs/` every 10 s and finds each new `ended.json`. A job whose unit
   is gone with no `ended.json` a minute later ended in a way zab can't tell (its `_ended` never
   ran). At its start, the watcher marks the jobs of an earlier boot that a VM stop cut off
   `lost` (*Restarts, wakes and boots*), and handles
   the ends it missed while the bridge was down, once each, as the store records.
2. **The end post.** One new message in the session's topic, at its card's location (§4.4): a
   bridge note (§4.9), never edited, mentioning the job's **owner**, the sender of the message
   that started the turn the job started in (§4.8); a post for several jobs mentions each of
   their owners once:
   ```text
   🔧 **Bridge** (not Claude): @**Alice** background job `rank-search` finished: exit 0 after 2 h 13 min. Claude will report on it.
   ```
   The other endings are ⚠️ notes: `failed: exit 1`, `was killed by signal SIGKILL`, `reached
   its 12-hour limit and was stopped`, `ran out of memory and was stopped`, `was cut off when the
   VM stopped` and `ended, but zab couldn't tell how`. The last sentence says what follows:
   "Claude will report on it.", nothing when no report turn is due, or, for a short job or past
   the cap (below), "Send a message to have Claude report on it."
   - **Only zab's own words** reach Zulip: the job's name, which the pattern allows, and numbers.
     No log and no command line.
   - **Several jobs** of one session whose ends one pass of the watcher finds share one post, a
     line each, and one report prompt. An end found while a report turn runs, or while its
     prompt is on its way, is past the cap: its prompt waits as a note (step 3). One due a
     report turn and found while a turn that a person's message started runs reaches that turn
     as any message does (step 3).
   - **A job that ends while the turn that started it still runs** is the agent's to see: it is
     posted when that turn ends, unless `zab job status`, `log` or `list` showed the agent its end
     first (`seen`). So a loop of short jobs that the agent checks posts nothing.
   - **No end post** for an unattached job, for one the agent stopped (it did so in a turn, which
     says so), and for one stopped with `!stop NAME` or `!stop jobs`, whose reply is its end post
     (below).
   - **A post that doesn't go out** (its card unconfirmed, §4.4; Zulip refusing it; an outcome
     unknown) is tried again at about 1, 3, 7, 15 and 31 minutes, never once a pass (#754), then
     dropped with a log line within the hour. Its tries are counted in the store before each
     goes out (`job_posts`, §6.2), so that they survive a restart; a send whose outcome isn't
     known is first looked for, by the tag it carried, and isn't sent again if found.
3. **The report turn** (on by default, D44). The end post becomes a message to the session from
   the job's owner, whose text is Appendix A.3's prompt, delivered as `!handover` delivers its
   own (§7.3): with the session idle, a turn starts (👀 on the end post); with a turn running, the
   prompt is steered into it (↪️, then ✅ when the agent takes it in), or held (⏳) for after it
   (§7.5). Only the post, with no report turn, for a job started with `--no-report`, under
   `[jobs] report = false`, for a session detached since the job started, and for a job lost at
   boot, whose note
   (Appendix A.3) waits for the next turn a person's message starts (below), so that the agent
   learns of it.
   - **A short job** (#1097, D45): one that ran less than `[jobs] report_min_minutes` (2 by
     default; recorded in `job.json` at its start, as `report_after_s`) has no report turn of
     its own. Its end post still goes out, asking for a message (above), and its prompt waits
     as a note (below). `zab job start --report` gives a job a report turn however short it
     runs; the cap still holds for it, and `[jobs] report = false` still means no report turn
     at all. A short job whose end shares its post with one that is
     due a report turn is reported in that turn, which runs anyway. A job that left no end
     time (it "ended, but zab couldn't tell how") isn't short.
   - **Never lost to a crash:** the prompt's pending delivery (which a restart delivers again,
     as any message's), or its note, is written in the transaction that marks the jobs' ends
     handled, so both commit or neither does; a failed write leaves the end for the post's next
     try, which first looks for a send that may have landed (best effort, as above) and doesn't
     send again if it finds it. The prompt goes to the
     session once that transaction has committed (Codex round 2 on #970).
   - **One message per end post:** a post that carries several jobs may be found landed for
     some of them on one try, and for the rest on a later one (the others' records didn't read
     at the first). The session takes one message per id, and drops a second with the post's
     id, so a later part's prompt, when one is due, waits as a note (below) if the post's
     message is pending already or the session has taken it (Codex round 3 on #970). It goes to
     the session with the post's id otherwise: when the earlier parts delivered no prompt
     (their jobs `--no-report`, short, or past the cap), or theirs reached a session that took no turn
     and waits as a note itself. So no job's report is dropped or given twice: one that waits
     comes with the next turn a person's message starts, and the watcher logs it
     (`event="job_report"`).
   - **The cap:** at most 1 report turn in a row in a session with no message from a person in
     between (D45; 3 before #1097). Past it, the end post asks for a message (above), and the
     prompt waits the same way.
   - **Notes that wait** (`job_notes:<session id>` in the store's `kv`, a JSON list): a lost job's
     note, a short job's prompt, a prompt past the cap, and one whose post went to the session
     already (above). They
     never start a turn: not by themselves, nor at
     `!status`, a start of the bridge or a reopen, and they survive restarts. The next turn the
     session starts for a person's message, a `!handover` included (a person's command, with its
     canned text), carries them at its head, between
     `[zab: background jobs]` and `[end of background jobs]`, before that message's text; a steer
     doesn't, and leaves them waiting. They are passed on once, when that turn's start is
     accepted, and a rejected start keeps them. They are not §7.5's held messages, which start a
     turn as soon as the session is idle.
4. **Zulip's limits** (§4.10, #754): an end post goes through the poster at the acknowledgement
   priority; a report turn is an ordinary turn, whose status message has §4.9's bounds; nothing is
   posted while a job runs, and an end post is never edited.

The watcher logs one line per end, `event="job_ended"`, with the id, the name, the session, the
result and the duration; never the command line, the environment or the log (§14).

**Idle stop.** A running job holds its VM up, whatever its load: idle stop lists the user's active
`zab-job-*` units, as it lists the `codex-app-server*` units, and says "stay up: 1 background job
running" (`workshop/admin/README.md` §8). The cap is each job's own `RuntimeMaxSec`, from `[jobs]
max_hours`, 12 by default: at the cap systemd stops the job and the end post says so, and once
the job and its report turn have ended, the VM's timeout runs again. So a job holds its VM up for
at most `max_hours` VM-hours. Idle stop holds to each unit's own cap too: it ignores a
`zab-job-*` unit once it has been active for longer than its `RuntimeMaxUSec` plus 15 minutes,
and one with no finite `RuntimeMaxUSec` (`infinity`: not a unit `zab job` made) at all, reading
both with `systemctl --user show -p RuntimeMaxUSec,ActiveEnterTimestampMonotonic`, an argument
list (#924). **The bound per VM** counts from the
end of the last turn that a person's message started. A job can't start another (`zab job start`
refuses inside a job, above), and at most 1 report turn follows without a person's message (the
cap), able to start jobs. So from then on, the jobs of that last turn and of the report turn
can keep the VM up for at most about 2 × `max_hours` VM-hours, 24 at the default 12, then the
VM's idle timeout, at AWS's on-demand price of its type
(`zab.admin.costs`). Time spent inside a turn
isn't capped, and comes on top: a turn runs as long as its agent works, and can start and wait
on one capped job after another meanwhile. A unit the
agent starts itself, outside `zab job`, isn't bound by this: idle stop counts only `zab-job-*`
units, and only within their own cap (above), so such a unit holds the VM up only through its
load, as before.

**Limits, per machine** (`[jobs]`, §5.2). There is no limit per topic or session (D44: a
participant often works in one topic at a time).

- **Count:** at most `max_running` jobs run on the machine, 4 by default: all bots and sessions
  together, unattached ones included.
- **Memory:** all jobs together get at most `max_memory_percent` of it, 75 by default, the
  slice's `MemoryMax`, and no swap, its `MemorySwapMax=0`. On the test VM, which has 8 GB of
  swap, a job past `MemoryMax` alone was swapped out and ran on, slowing everything else: at a
  256 MB limit it sat at 267 MB resident and 825 MB of swap until stopped a minute later; with
  `MemorySwapMax=0` it was oom-killed in 0.3 s (#655 V2). A job past it ends with `oom-kill`,
  and the bridge, the agents and their Lean servers run on.
- **CPU:** `CPUWeight=50` and `Nice=10`. **Tasks:** 4096, all jobs together. **Time:**
  `max_hours` each.
- **Disk:** `zab job start` refuses at 90% full, and a log stops at 1 GiB.

**Restarts, wakes and boots.**

- **A bridge restart** (`!restart`, a rollout, the watchdog, a crash) and **`!restart codex`**:
  jobs run on, outside both units. At its start, the watcher handles any end it missed.
- **A VM stop, reboot or wake:** jobs die with the VM. A clean shutdown stops the user manager,
  which stops each job and runs its `_ended` while the manager is `stopping`; a crash runs none.
  A job then gets about 5 s between SIGTERM and SIGKILL, not 15: Ubuntu's
  `user@.service.d/timeout.conf` gives the manager `TimeoutStopSec=5`, with `KillMode=mixed`.
  At its start, the watcher marks each job of an earlier boot (by `job.json`'s boot id) `lost`
  whose `ended.json` is missing or says it ended while the manager was `stopping`, and posts "was
  cut off when the VM stopped", with no report turn: its note waits for the next turn a person's
  message starts (*Notes that wait*). **zab never restarts a job:** running one twice may
  not be safe. The agent and its user decide, and the instructions ask the agent to write
  checkpoints. Idle stop never stops a VM while a job runs, so a lost job comes from a person's
  stop, a reboot or an AWS event. The waker doesn't change.

**`!stop` and `!restart`** (D44).

- **`!stop` and 🛑 stop the turn only;** jobs run on. Where the session has running jobs, the
  bot's answer to `!stop` (with a turn running, a line of its own) adds: "Background job
  `rank-search` keeps running: `!stop rank-search` stops it, and `!stop jobs` stops all of this
  topic's jobs."
- **`!stop NAME` and `!stop jobs`** stop this bot's running jobs in this topic. NAME must match the
  pattern and name a running job of the session; the bot then writes `stopped.json` and runs
  `systemctl --user stop zab-job-<id>.service`, an argument list, which stops the job's whole
  cgroup, its `setsid` children included (#655 V3), and returns once its `_ended` has run; if the
  stop fails, or the unit wasn't running, it removes `stopped.json` again. No report turn
  starts. The reply, once the units have stopped, is the end post, with no mention: "⏹ Stopped
  background job `rank-search` after 41 min." Without such a job: "No background job `NAME` is
  running here." Unmentioned, §4.6 says which bot answers.
- **The sentinel's `!restart`, and `!restart codex`:** jobs survive, and both replies say
  "background jobs keep running" (§13.5).
- **`!detach`:** jobs run on, attached as they were at their start, and their ends are posted in
  the topic, with no report turn.
- **The agent** stops a job with `zab job stop NAME`, which writes `stopped.json` first the
  same way.

**The cost on the participants' plans.** A running job costs the plan nothing: it is a process on
the VM. A report turn is a whole turn of the agent over the conversation, usually several model
calls, and reads the log's end. After a job longer than an hour, the prompt cache's life, its
first call writes the whole conversation to the cache again (#1094), the cost of a long message.
Waiting in the turn instead costs one model call every 30 to 50 s: 150 to 240 for a 2-hour job.
The bounds: one report turn per end, with ends combined; none of its own for a job under `[jobs]
report_min_minutes` (2); at most 1 in a row without a person's message; `--no-report` (D45). The
instructions tell the agent what a report turn is, when it comes and what it costs, and to say
that it uses the plan.

**Security** (§12.1).

- **No shell strings:** the argument list goes into JSON, then to `subprocess` with no shell;
  `systemd-run`'s arguments hold only zab's path, the id and numbers from the config; Zulip text
  never starts a job; `!stop NAME` runs `systemctl` with an argument list, after the checks above.
- **No new privilege** (above). `job.json` is mode 0600, its environment scrubbed, and it is never
  posted or logged.
- **What reaches Zulip:** the job's name and numbers. The log reaches only the agent, which reads
  it with its own tools (Appendix A.3).
- **Another topic:** a stale or wrong `ZAB_SESSION` doesn't make zab post elsewhere: the session
  must be the bot's own and have had a turn running at the job's start. That guards against
  mistakes, not against a prompt-injected agent, which runs as the bridge's user and can write
  any job's files, as it can read the bot's zuliprc (§12.2). A job's processes are the agent's,
  as its tool calls are, and zab reads no credential file.

**Not yet:** a `jobs` column in
`status.py`, for the organizers' `!status` and the console; `final_sync.py` and `!retire`
reporting running jobs; per-job CPU in DM `!vm`; `zab job wait NAME --timeout 50`, for polling
within a turn; an `admin.toml` key for a workshop's cap. Out of scope: a job that survives a VM
stop (checkpoints are the agent's), scheduled or recurring jobs, and jobs across machines.

## 8. Codex backend

The reference is the app-server README for the pinned Codex version, together with its generated schema (§8.3). Every method and notification name below comes from that README. Treat the parameter details as **VERIFY**.

### 8.1 Deployment modes

**`connect = "daemon"` (default).**

- A long-lived `codex app-server --listen unix://` runs as a systemd user service (§13.3), using the default socket `$CODEX_HOME/app-server-control/app-server-control.sock`. zab connects to it.
- A `codex` TUI started on the same machine attaches to a running daemon on the default socket; `codex --remote unix://` forces that.
- Two benefits:
  1. Threads and running turns survive bridge restarts.
  2. The same thread can be driven from Zulip and from a terminal (G6), once the bridge has loaded it (§8.6).
- If the daemon is not running at startup, the backend is marked down (§7.1). The bridge must not start its own daemon; the service manager owns it.

**`connect = "spawn"`.**

- zab spawns `codex app-server` itself as a child process (stdio, newline-delimited JSON) and owns it.
- There is no co-presence, and running turns die with the bridge.
- It exists for machines where running a daemon is impractical, and as a fallback if the socket transport misbehaves.

Only one app-server process may own a `CODEX_HOME` at a time, because paginated threads allow a single writer process. `zab doctor` must warn when it finds more than one app-server process for the same user.

### 8.2 Connection

**Daemon mode.**

- Use a websocket over the unix socket: `websockets.asyncio.client.unix_connect(path, "ws://localhost/")`.
- Set `max_size=None`. The library's 1 MiB default is far too small: resume responses can exceed 50 MB.
- Enable ping and pong with a 20 s interval.

**Spawn mode.** One JSON object per line on stdin and stdout.

**Handshake.**

```json
{"id": 0, "method": "initialize", "params": {
  "clientInfo": {"name": "zab", "title": "Zulip Agent Bridge", "version": "<zab version>"},
  "capabilities": {"experimentalApi": true,
    "optOutNotificationMethods": ["item/agentMessage/delta", "item/reasoning/summaryTextDelta",
      "item/reasoning/summaryPartAdded", "item/reasoning/textDelta", "item/commandExecution/outputDelta",
      "item/plan/delta", "item/fileChange/patchUpdated", "command/exec/outputDelta"]}}}
```

Then send the `{"method": "initialized"}` notification. Record the `codexHome` returned by `initialize`, and log the user agent.

**Reader.**

- One reader task demultiplexes three kinds of message:
  1. responses, matched by `id` to pending futures;
  2. notifications, which go to the event pump;
  3. server-initiated requests (those that have both `id` and `method`), which are answered, or left to the terminal whose turn asked (§8.5).
- The reader must never block.
- Error `-32001` ("Server overloaded; retry later.") is retried with jittered exponential backoff, at most 5 attempts. `thread/resume` is not: it follows the check that no other client holds the thread (§5.5, §8.6), and another client could load the thread during the pause (#1592). The use that needed it fails, and the next one (for a session in `error`, `!status`) checks and resumes again. Nor is it sent again when refused because the thread is closing: §8.4 opens the session without it (#1646). Two requests are sent again only after a check made after each pause (#1626): a `turn/start`, not once the bridge has seen its thread close, since another client may have loaded it in its own environment (§5.5); and a side question's, only after its fork's MCP servers are read as off again (§8.10). The check covers the pause: the send after it can still wait, as a first one can.

The opt-out list keeps traffic small. The bridge does not stream text, and the final agent message arrives complete in `item/completed`.

### 8.3 Version pinning

- The pinned Codex CLI version is recorded in `docs/DECISIONS.md` and checked by `zab doctor`: a different version produces a warning, not a failure.
- Both agent CLIs' pins, their versions, the SHA-256 of their downloads and that of the program in Codex's package, are in `src/zab/pins.py`, which the doctor, the image build and the rollout read. A release moves them, and its rollout applies them: right after installing the release and its configuration, it brings each VM's Codex and Claude Code to the release's pins where they differ, keeping the previous version (`workshop/admin/README.md` §2). The configuration resolves both binaries' paths when the bridge starts, into the package or version directory. So the bridge runs Claude Code's new version from its restart on, which the rollout's `zab service install` does after the switch; and that install rewrites the Codex daemon's unit, which names its package, and restarts a running daemon onto the new version, which ends a Codex turn running then.
- Nothing else is meant to move a VM's Claude Code. The managed settings of a VM launched since #1413, or of an older one once `!trust-fix` has run there, set `DISABLE_UPDATES=1`, so `claude update` and `claude install` refuse. The rollout's step runs neither: it downloads each pinned file, checks its SHA-256 and links it itself. The setting is Claude Code's alone. Of Codex only the update check is off (`check_for_update_on_startup = false`): an agent can still replace it, and the next rollout brings one whose program isn't the pinned package's, by its SHA-256, back to it, unless a process still runs from the changed package: the VM's row then fails, nothing changed, and says what to stop first (`workshop/admin/README.md` §2, step 1).
- For each pinned version, commit the output of `codex app-server generate-json-schema --out docs/protocol/codex-<version>/`.
- Contract tests replay recorded JSON-RPC fixtures (§15.2) and validate them against that schema.
- Codex on the workshop VMs is upgraded only with a bridge release whose pin is the new version,
  with its schema and fixtures (`docs/testing/codex-workshop-settings.md`). Run
  `docs/testing/codex-bridge-restart.md` on it too: the refusal of a closing thread (§8.4) is
  recognized by its words.

### 8.4 Backend operations

| Contract method (§ types.py) | App-server calls |
|---|---|
| `create_session(spec)` | `thread/start` with `cwd`, `config` (the identity policy of §5.5), `serviceName: "zab"` and `developerInstructions`, the context prompt (Appendix A.1; the field is in the 0.157.1 schema: DECISIONS, 2026-09-27), plus `approvalPolicy: "never"` (§7.6) and non-empty `model` and `sandbox` (the legacy shorthand; switch to the experimental `permissions` profile only after verifying it). Then `thread/name/set` with `{threadId, name}`. |
| `open_session(id, spec)` | `thread/resume` with `{threadId, excludeTurns: true}`, `config` (the identity policy of §5.5) and non-empty `developerInstructions` from the spec, but for a thread still loaded for this session (below). Codex 0.157.1 does not reliably apply new resume instructions to existing history: also prefix the first accepted start/steer input after opening with `<zab-context>…</zab-context>` (§A.1), retaining the prefix across rejected submissions. Then `thread/turns/list` with `{threadId, limit: 2, sortDirection: "desc", itemsView: "summary"}`. From these, fill `SessionInfo.active_turn_id` (a turn still in progress) and `SessionInfo.last_turn` (the latest completed turn: id, status, final text, error) for reconciliation (§7.8.1). The event stream runs meanwhile: a `turn/completed` it handled during the call, for a turn the list shows running or not at all, is taken as newer than the list, and that turn is the `last_turn`, with its answer (issue #306). A completion handled before the call never overrides the list. A turn missing from the list because another client ran two newer ones within the same call is not told apart; reconciliation matches turns by id, so no answer goes to another turn. **A thread it holds loaded for this very session** is resumed as it is: `thread/resume` with `{threadId, excludeTurns: true}` alone, without `config` or `developerInstructions` (#1794). Given either, Codex shuts an idle thread without a client down, as after a restart of the bridge alone, and loads it again: the commands its turns left running end, and it took 2 s each on the test VM (DECISIONS, 2026-12-24, #1788, #1794). **The load's mark** says for whom a thread was loaded. Every `config` the bridge sends, with `thread/start`, `thread/fork` or `thread/resume`, has one entry beside the environment: `mcp_servers.zab-load-<digest>` = `{command: "true", enabled: false}`, an MCP server that never starts, named by the first 16 hex digits of a SHA-256 of the commit identity, the bot and the session. After every resume, and before any turn, the bridge asks `mcpServerStatus/list` with `{threadId, serverName: <the name>, detail: "toolsAndAuthOnly"}`, which answers by the configuration the thread is loaded with now: that entry, or none. The resume comes first, since Codex reloads no thread that a client holds. A thread that may be the bridge's own load (§8.6) is resumed with its ID alone and asked. **With the mark,** it stays as it is. **Without it,** as where a terminal loaded it, or Codex unloaded it just before, the bridge leaves it (`thread/unsubscribe`), resumes it with `config` and `developerInstructions`, and asks again. Still without it, a turn runs there or another client holds the thread, for which Codex ignores both: the bridge leaves it and refuses the session (§5.5). An error, an answer that can't be read and none within 30 s count as no mark. What Codex tells of the thread between a resume and its mark is passed on only then: of a turn that a terminal begins in a thread which the bridge leaves, it would hear the start and not the end, so nothing of that turn is. Where the open fails, a refusal included, nothing is passed on at all, unless the thread was open before and still is: a turn of its own that ended meanwhile is settled by the open that succeeds, with its answer. Nothing is asked after the bridge's own `thread/start` or `thread/fork`. A thread whose record names another mark, one attached from another session, is resumed with both at once, and used if Codex ignored them and the thread has the mark that the record names. A record that names none, a release's before #1794, vouches for no mark but the session's own (§5.5). An open that is cancelled, or whose connection ends, leaves the thread unread, so the next turn there resumes and asks first; so does a report that the thread was unloaded, by `thread/closed` or by the status `notLoaded`. The journal says which way a thread was taken: `resumed as it is`, `loaded for this session` or `joined as it is, loaded for the session it was attached from`. **A thread the app-server doesn't hold loaded** is not resumed (#632): `thread/read` (`includeTurns: false`) reports its `status` `notLoaded`, as for every thread after a boot or a wake, and `thread/turns/list` reads the same snapshot from the rollout, a turn the app-server lost listed `interrupted`. Its next turn, `!fork` or `!btw` resumes it first (§8.6), and so does its first `!model` or `!effort`: the defaults a change and a reset are resolved against are the ones a resume reports, while `thread/read` gives the persisted model and effort, or null when unavailable, which are only shown meanwhile. Each loaded thread runs its own MCP servers (on the VMs, a `lean-lsp-mcp`), so the threads loaded after a boot are the sessions used since, not every session of the store. A read that fails, or a turn listed in progress, resumes the thread at once. **A thread the app-server is closing** (#1646) still reads loaded, and its `thread/resume` is refused: `-32600`, `thread <id> is closing; retry thread/resume after the thread is closed`. It is idle, without a client for a minute, as after a restart of the bridge alone. That refusal, of that thread, matched by method, code and words, opens the session as for a thread not loaded, from `thread/turns/list`, at once and without another resume; its next use waits for the close (§8.6). Another open while it still closes, a reopen or an `!attach`, is refused by the identity check (§5.5), until it has closed. If a turn is listed in progress, or the list fails, the refusal stands, as every other one does. Whichever it is, no earlier record vouches for the thread after that refusal: until the bridge has loaded it again, it is checked as one of unknown commit identity (§5.5), also where no `thread/closed` comes and, for a topic's session, after a restart of the bridge, since its stored record is dropped too (#1646); a detached session's stored record stays. |
| `lookup_session(id, turn)` | `thread/read` with `includeTurns: false`, and none where Codex has no such thread. With `turn` (§7.8.1, #1802), `thread/turns/list` with `{threadId, limit: 100, sortDirection: "desc", itemsView: "notLoaded"}` too, page by page by `cursor` until that turn comes: `active_turn_id` while it is in progress, or is the thread's newest, listed `interrupted` with no `completedAt` while the thread's `status`, read again after the list, is `systemError`, else `last_turn`; neither where no page has it. Both load nothing (DECISIONS, 2026-11-05, #632). |
| `list_sessions(cwd)` | `thread/list` with `{cwd, limit, sortKey: "updated_at", sourceKinds: <all kinds>}`. Without `sourceKinds` the server returns only interactive sessions. A list longer than 100 is asked for in pages of 100, by `cursor`, as a live probe read 653 threads in 0.65 s (DECISIONS, 2026-11-05, #858); the schema names no largest page. The kinds are the 0.157.1 schema's: `cli`, `vscode`, `exec`, `appServer`, the `subAgent…` kinds and `unknown` (DECISIONS, 2026-09-27). |
| `start_turn(id, input)` | `turn/start` with `{threadId, clientUserMessageId: input.client_id, input: [{type: "text", text}, …{type: "localImage", path} for image attachments]}`, plus `approvalPolicy: "never"` (§7.6) and any pending setting overrides (`model`, `effort`). Returns `turn.id`. |
| `steer(id, turn, input)` | `turn/steer` with `{threadId, expectedTurnId: turn, clientUserMessageId, input}`. The server rejects this when no turn is active or the turn cannot be steered; return that as an error. |
| `interrupt(id)` | `turn/interrupt` with `{threadId, turnId}` for the turn that is active when it is called: another that begins meanwhile, such as a terminal client's, is left alone, and while it runs so are the thread's sub-agents, which may be its own (#1805). One that an ended turn left running is stopped, a terminal's turn too, as by a `!stop` with no turn running (§7.7). The turn then ends with `turn/completed`, status `interrupted`. It doesn't reach the thread's sub-agents (DECISIONS, 2026-11-05), so their running turns are interrupted too (#660). The stop walks every spawn the events reported (§8.5: an interrupt or a message from another thread makes no sub-agent of it), whatever each sub-agent's state, since a running grandchild can sit under an idle child: breadth first, each thread once, at most 8 levels down. It interrupts a sub-agent only if its turn runs: first the ones the events told of, whose turn ids the daemon sent, so that the thread's answer doesn't call them running; then the thread's own turn; then, walking also the edges of the daemon's loaded threads, any that is `active`, whose turn in progress `thread/turns/list` gives. A running sub-agent's turn keeps its thread loaded, so `thread/loaded/list` (every page) holds it, and its `thread/read` (`includeTurns: false`, which loads nothing) gives its `parentThreadId`, set only on a sub-agent; an unloaded idle sub-agent between it and the thread is read for the next edge up, a level at a time, 8 levels at most. Every loaded thread but a topic's own session is read, 8 reads at a time. Only `parentThreadId` makes an edge: a thread's `sessionId` is its whole tree's, beyond the topic's thread when that is itself an attached sub-agent, and a thread without a parent is none (Codex round 1 on #861). A tree deeper than 8 levels, in the walk or up from a loaded thread, leaves the pass incomplete. `thread/list` lists no sub-agent thread on 0.157.1, whatever it is asked, and isn't asked (DECISIONS, 2026-11-05, #858). That last pass runs also when the thread's turn ended meanwhile, or its interrupt was refused, which is reported after it. A sub-agent thread that is itself an open session, attached in another topic (`!attach` lists sub-agent threads), is left to that topic's `!stop`, with all below it. The last pass stops again a sub-agent the first one stopped if the thread, still running then, resumed it with a new turn: it skips only the very turns already interrupted. Each sub-agent step has 10 s, and its failure never holds back the thread's stop. Their exec sessions run on: Codex ends them only when a thread shuts down. |
| `stop_subagents(id)` | `!stop` with no turn running (§7.7, #847): `interrupt`'s last pass alone, the walk of the thread's sub-agents with the edges of the daemon's loaded threads, which needs neither a turn nor the thread loaded, and loads nothing: a thread reopened unloaded (§7.8.1) stays so. First `thread/read` with `includeTurns: false`, which loads nothing: a thread `active` runs a turn the core doesn't drive (§8.6), so nothing is stopped (`TurnElsewhere`). It is read again before each sub-agent's interrupt: once a read shows such a turn, the rest are left alone, with `TurnElsewhere` if none was stopped yet, else `unseen` with the number stopped (#1626). The bridge logs how many loaded threads it read, how many were sub-agents, and in how many seconds (`subagent_loaded`). Returns `SubagentStop(stopped)`: how many sub-agent turns it interrupted. The loaded threads, all read, hold every running sub-agent, one no event of this connection told of included (after a bridge restart), so it reports `unseen` only when not all could be read (DECISIONS, 2026-11-05, #858). Each read's edge counts as soon as the read completes, so a read past the budget keeps those found before it (Codex round 2 on #861). Any step that fails, or a tree deeper than the cap, makes the result `unseen` with what it stopped, or raises `BackendUnavailable` if it stopped none: the loaded threads' list or a read, a sub-agent's lookup (`thread/turns/list`), or its `turn/interrupt` refused while its newest turn is still in progress (a refusal after that turn ended is a turn that just ended). On `interrupt`'s path such a failure is logged, and a sub-agent the events track that still runs is in the turn's answer (§8.5's note). |
| `update_settings(id, s)` | Validate against `model/list` (§7.9: the catalog, kept 5 minutes and read again before a refusal), keep the settings and send them as overrides on the next `turn/start`, where they persist for later turns. After a turn, `!model` and `!effort` name what it was given, whether or not a `thread/settings/updated` follows, until a later change (#1588). `thread/settings/update` (experimental) may be used instead once verified. |
| `rename(id, name)` | `thread/name/set`. |
| `fork_session(id, spec)` | §8.8: `thread/turns/list` `{threadId, limit: 2, sortDirection: "desc", itemsView: "notLoaded"}` for the newest turn not `inProgress`, then `thread/fork` with `{threadId, lastTurnId: <that turn>, cwd: spec.cwd, excludeTurns: true, developerInstructions, config: <the identity policy, §5.5>}`, `approvalPolicy: "never"` (§7.6) and the effective `model` and `sandbox`; then `thread/name/set` on the child. Its turns carry its settings, `effort` included, as the parent's turns carry theirs. |
| `side_question(id, question, timeout_s)` | §8.10: `thread/turns/list` for the boundary, `thread/items/list` for a running turn's progress, `config/read` for the MCP servers, plugins and apps to turn off, then `thread/fork` with `ephemeral: true`, `mcpServerStatus/list` for its thread (every server `disabled`, else refused), read again before a `turn/start` that is sent again (§8.2), and one `turn/start` on it, read-only with approval `never`, then `turn/interrupt` if it still runs and `thread/unsubscribe`. |
| `workspace(cwd)` | `LocalWorkspace(cwd)` in Phase 1, since zab and Codex run as the same user. See §12.3 for the cross-user variant. |
| `doctor()` | Check that the socket connects and `initialize` succeeds; `codex --version` matches the pin (a warning otherwise, §8.3); the account is signed in (`account/read` with `refreshToken: false`, which reports the account: DECISIONS, 2026-09-27); there is exactly one app-server process. |

### 8.5 Event mapping

| App-server message | Contract event |
|---|---|
| `turn/started` | `TurnStarted(turn.id)` |
| `model/rerouted` | A repeat of `TurnStarted` with `moved` (B.2): the server answered with `toModel`. Not for the same name with a date after it. Its `reason` isn't shown: Codex sends the event whenever the server's name for the model isn't the request's, and gives each the one reason 0.180.0 has, `highRiskCyberActivity`. Codex asks for the thread's model again in the next turn by itself (issue #1941) |
| `item/started`, `item/completed` | `ItemStarted` / `ItemCompleted` with an `ItemInfo` (below) |
| `turn/plan/updated` | `PlanUpdated(steps)` |
| `thread/tokenUsage/updated` | `UsageUpdated`, carrying the thread's cumulative total. The per-turn figure for `TurnCompleted.usage` is the difference between the totals at the turn's end and at its start. |
| `turn/diff/updated` | Keep the latest diff per turn; attach it to `TurnCompleted.native_diff` |
| `turn/completed` | `TurnCompleted`: `status` from `turn.status`; `error` from `turn.error` (below); `final_text` = text of the last `agentMessage` item completed in this turn, tracked from the items. Where none came since the connection's start, or since it last left the thread (`thread/unsubscribe`), a later one may have come unheard: then it is that of `turn.items`, if there is one. The end of a turn that completed holds its answer there, for a client that didn't hear it too, and an interrupted turn's holds nothing, as seen at 0.177.3 (#1799; DECISIONS, 2026-12-24). It isn't taken otherwise: by Codex's source, an interim message (`phase: commentary`) that came after the answer is left out of it. If sub-agents of the thread still run (below), a ⚠️ bridge note follows the text (#660): Codex starts no turn when such a sub-agent finishes, so its answer won't reach Zulip (DECISIONS, 2026-10-25, B2). The note says to ask Codex about it in a new message, or to send `!stop`, which stops it with no turn running (§7.7). |
| `error` | Remember it for the turn's `TurnCompleted`. If the error is not tied to a turn, emit an `error` `Notice` that says Codex reported it (Appendix B.4): its message, redacted, or for a sign-in failure (`AUTH`) the `!login` sentence and nothing of its text (§4.6; #1439). |
| a server request in a turn of the bridge's: `item/commandExecution/requestApproval`, `item/fileChange/requestApproval` | Declined (`{"decision": "decline"}`), with a line in the journal, which names the request's method and nothing of its content, and an `info` `Notice` that says so in plain words (Appendix B.4): nothing failed for the user. No such turn is told to ask (§7.6), so this is a turn begun before #1520, or a change in Codex |
| `thread/name/updated` | `SessionChanged(title=…)` |
| `thread/status/changed`, `thread/closed` | Internal bookkeeping (§8.6) |
| any other server request in a turn of the bridge's (`item/tool/requestUserInput`, MCP elicitation, …) | A JSON-RPC error "not supported by zab", with the same line and `Notice`. Relaying `requestUserInput` (posting the questions, with the owner's next message as the answer) is not built. A request that names no turn, as `attestation/generate` does not, or a turn that isn't the bridge's, gets no answer and no line. |

`ItemInfo` construction:

| Item type | `ItemInfo` |
|---|---|
| `userMessage` | `USER_MESSAGE`; `text` joined from the text parts; `client_id` from `clientId`. A steer's item comes when Codex takes the input in, not with the `turn/steer` response: in the `steer` fixture (0.157.1), 2.9 s after the response, as the running command completed (DECISIONS, 2026-10-25) |
| `agentMessage` | `AGENT_MESSAGE`; `text` |
| `reasoning` | `REASONING`; `text` = the summary parts joined; `title` = the first bold heading or first line |
| `commandExecution` | `COMMAND`; `title` = the command, shortened to 120 characters; `exit_code`; `duration_ms`; `status` (`declined` maps to `DECLINED`) |
| `fileChange` | `FILE_CHANGE`; `title` = the changed paths; `detail` = the concatenated diffs |
| `mcpToolCall` | `TOOL_CALL`; `title` = `server.tool` |
| `collabAgentToolCall`, `collabToolCall` | `SUBAGENT` |
| `subAgentActivity` | `SUBAGENT`; `title` = `sub-agent <agentPath> <kind>` |
| `webSearch` | `WEB_SEARCH`; `title` = the query |
| `contextCompaction` | `COMPACTION` |
| `plan` | `PLAN` |
| anything else | `OTHER`, with the type name as `title` |

**A thread's sub-agents** (#660) are tracked from what the daemon sends (codex-rs 0.157.1; DECISIONS, 2026-11-05). Under multi-agent v2, the VM's model's, the parent's `subAgentActivity` items say when one is spawned (`started`), stopped by the model (`interrupted`) or done (`completed`, sent under the spawning turn's id even after that turn ended). A message to one (`interacted`) changes nothing: `send_message` only queues it for an idle sub-agent, and a `followup_task` that starts it again shows as the sub-agent's own `turn/started`. Under v1, a `spawnAgent` `collabAgentToolCall`'s `receiverThreadIds` are new ones, and any call's `agentsStates` give their last known status. The daemon subscribes every connection to a new thread, so a sub-agent's own `turn/started` and `turn/completed` arrive too: a failed or stopped one sends no activity item. `pendingInit` and `running` mean still running. A thread's sub-agents are kept with their last state, never dropped: one that ended can be started again, and its own `turn/started` can come before the parent's `interacted`. Its own turns can come before the parent's item that names it, too: when that item comes, a turn of its that runs, or how its last one ended, gives its state, over any snapshot of it in a v1 item's `agentsStates` (its spawn, a `wait`, a `close_agent`): its own turns, once seen, are newer. An end the parent's items report while the sub-agent's own newer turn runs (a late `completed`) is ignored: its own `turn/completed` ends that turn. Only the thread's own sub-agents are counted, not theirs: a grandchild's answer goes to the sub-agent that spawned it. Only a spawn (v2's `started`, v1's `spawnAgent`) makes a sub-agent of the thread. Its other items (`interacted`, `interrupted`, `agentsStates`) update only a sub-agent it spawned, since a message, an interrupt or a wait can target any thread of the daemon, another thread's sub-agent included; `!stop` walks these relations (§8.4). The tracking is in memory, and a new connection to the daemon forgets the states and the old sub-agents' turn ids, since their events stop coming, and on v1 a `wait` makes one running again only once its own `turn/started` has come: after a bridge restart or a reconnection there is no note for a sub-agent that was running.

`codexErrorInfo` → `ErrorKind` (`codex_events.ERROR_KINDS`, #1521):

| Codex value | `ErrorKind` |
|---|---|
| `usageLimitExceeded`, `sessionBudgetExceeded`, `rateLimitExceeded`; the spend limits `apiKeySpendLimitExceeded`, `projectSpendLimitExceeded`, `organizationSpendLimitExceeded` (0.177.3), `gatewaySpendLimitExceeded` (0.180.0) | `USAGE_LIMIT` |
| `contextWindowExceeded` | `CONTEXT_WINDOW` |
| `unauthorized` | `AUTH` |
| any object variant whose `httpStatusCode` is 401, one no committed schema names included (the schema's: `httpConnectionFailed`, `responseStream…`, `responseTooManyFailedAttempts`; #1439) | `AUTH` |
| `httpConnectionFailed`, `responseStreamConnectionFailed`, `responseStreamDisconnected`, `responseTooManyFailedAttempts`, with any other status, 429 included, or none; `serverOverloaded`, `internalServerError` | `NETWORK` |
| `sandboxError` | `SANDBOX` |
| a policy's refusal (`cyberPolicy`, `bioPolicy` (0.177.3), `misalignmentPolicyViolation`), `flexUnavailable`, `modelNotFound`, `policyCapacityUnavailable`, `tooManyDenials`, `badRequest`, `threadRollbackFailed`, `inferenceHookDenied`, `activeTurnNotSteerable`, `other` (but for a cut stream, below), and a code no committed schema names, but at a 401 (above) | `OTHER` |

A 429 forwarded on a network variant is no usage limit: the ones seen were a limit on requests a minute (#842), for which the advice to send the message again is right. `serverOverloaded` and `internalServerError` are `NETWORK` by their names, which the schema doesn't describe. `additionalDetails` is not read (#1565; DECISIONS, 2026-12-22).

**A cut stream.** An error whose code is `other`, or that has none, and whose message begins with "stream disconnected before completion" is `NETWORK` (`codex_events.CUT_STREAM`): so 0.177.3 ends a turn whose answer's stream was cut, and cut again at each of its five retries (the verification log, 2026-12-24; #1565). A 401 is `AUTH` there too. Another wording is `OTHER`, with Codex's message alone, and so is a content filter's stop, a policy's refusal, though its message begins with the same words: "stream disconnected before completion: Incomplete response returned, reason: content_filter" (`codex_events.FILTERED`; read in the source at `rust-v0.177.3`, not seen on a run).

The values are the pinned schema's (0.180.0), in camelCase; an object variant is read by its one key (DECISIONS, 2026-09-27, "Approval and error shapes"). Every code of the pinned schema is in the table, each decided: contract tests (`tests/backends/test_codex_error_codes.py`) fail on a code of the pinned schema, or of a newer one committed, that `codex_events.ERROR_KINDS` lacks, on an entry for a code none of these schemas names, and on a code this table and `ERROR_KINDS` don't give the same kind, so that a pin move decides each code on purpose and updates both. They read a code as a backticked name in the first column; the row for an `httpStatusCode` of 401 is a rule, not a list of codes: its kind is held to what `codex_events.error_info` gives a variant no schema names.

### 8.6 Co-presence with the Codex TUI

- A `userMessage` item whose `clientId` is missing or unknown did not come from zab. Emit it as an `ItemCompleted(USER_MESSAGE)` with no `client_id`; the core mirrors it into the topic as `💻 *via terminal:*` followed by the quoted text.
- A turn started from the TUI still emits `turn/started` to zab when zab is subscribed to the thread: when zab has loaded or resumed it since its start, which after a boot or a wake is at the topic's first message (§8.4). zab handles it like its own turns: status message, then final answer.
- Both the TUI and zab, subscribed to one thread, received its approval request on 0.157.1 (DECISIONS, "M1 live verification", 2026-09-27). zab answers only requests of turns it started, and declines those (§8.5). A turn started in the TUI asks there, by the TUI's own policy, and zab says nothing of it.
- If `thread/closed` arrives for a thread with no active turn, or `open_session` left it unloaded (§8.4), its next turn, fork, side question, or `!model` or `!effort` while this process doesn't know the thread's defaults, resumes it first, one at a time. Another client may have loaded it meanwhile, in its own environment: it is checked as a thread with an unknown commit identity (§5.5), and refused if it is loaded. The refusal says what lets it go: quit that client, if any, and wait about a minute after any turn there ends, the app-server unloading a thread no client holds, then `!status`, or the `!attach` or `!fork` again; or restart the app-server when its turns are idle. The loader may also be the bridge before a restart, which the check can't tell apart, and the refusal says so. An unmentioned `!model` or `!effort` is refused quietly instead (§4.5). The identity the bridge loads a thread with is recorded (`applied_git_identity`) only once it has loaded it, never at an unloaded open, so a restart of the bridge alone checks a thread another client loaded first rather than trusting it. The record names the run of the app-server that load was made in (`applied_instance`: the boot's id, and the app-server process's id and start time; #830), and vouches for a thread only in that run: after a boot, or a restart of the daemon alone, every earlier load is gone, so a thread another client loaded before the bridge reopened it is checked too. It also names the mark that the load has (`applied_mark`; #1794): that decides how a loaded thread is resumed, and which mark it must have (§8.4). A record without its run (from before #830, or where the run can't be read) vouches for nothing. A thread the bridge's connection started, forked or resumed is its own load, for the identity it applied. A resume the bridge sent counts as its own load if what followed failed or was cancelled, and the next use resumes again. Whatever vouches for a thread, a turn runs only on the load's mark (§8.4). A load can close before its turn goes out (#1626): where the bridge handles a `thread/closed` after Codex has answered the load and before its last look, just before `turn/start`, the turn isn't sent, its message is held, the topic says that Codex closed the thread, and `!status` tries again.
- **The next use of a thread that `open_session` found closing** (§8.4, #1646) first waits, at most 30 s, until `thread/read` says `notLoaded` or `thread/closed` comes. Then it checks and resumes the thread as any unloaded one: no earlier record vouches for whoever loaded it since. One still loaded after the wait is refused as above, no turn started and the message held, and `!status` tries again. A `!fork` doesn't wait: it runs in the bot's message handler (§7.11), where a wait would hold up the bot's other topics. It goes straight to that check, so while the thread is still loaded, closing or another client's, it is refused at once, as above; once the thread is unloaded, the `!fork` sent again works.
- **Until zab has loaded a thread, a terminal client's turn on it is out of zab's reach:** it reaches no topic, `!stop` and 🛑 can't stop it (`!stop` says that a turn started outside Zulip is running, and stops none of its sub-agents, §7.7).

### 8.7 Attaching existing threads

- `!attach` with no ID lists the ten most recently updated sessions that can be attached, each once: id, name, preview and updated time (#1777; the same for both backends). Whoever can read the channel reads that list, each session's first message included, so it depends on the channel's privacy (§4.3) and on its people, counted as for the multi-party rule (§4.5), also with `bridge.multi_party` off:
  - **A private channel with one person: the project's sessions.** Those that ran in the project's `cwd`, a terminal's too: `list_sessions(cwd)`. And this bot's own detached ones that ran elsewhere in its repository, as with `--subdir`, or in a worktree that zab made of it (§10.1): the store tells which these are, by the `repo_root` (§6.1) that zab wrote in any of a session's bindings, no link in it followed. Projects of the config that share a repository list each other's.
  - **A public or web-public one, or more people, or unknown:** this bot's own detached sessions that had a topic in this channel and in no other. The answer's last line says so. A session's topic is where its card is (§4.4): so one that the owner brought here counts, by moving its card alone or, from a terminal, by `!attach <id>`.
- **For the sessions that the store tells,** the name, preview and time come from one `list_sessions(None)`, the agent's 1000 newest sessions of any directory: one that isn't among them is left out.
- **It also leaves out** a session bound to a topic now, which `!attach <id>` refuses; one whose newest binding, by `updated_at`, is another bot's; and one whose directory is gone. With none to list, the answer says so, and what to do: `!detach` in the topic that has the session.
- `!attach <id>`:
  1. `open_session`;
  2. post the card;
  3. post a recap: the thread's last user message and last final answer, from `thread/turns/list` with `itemsView: "summary"`;
  4. set the session state to `idle`, or to `running` if a turn is active.
- In daemon mode this lets a session begun at the terminal continue from Zulip, and vice versa.
- The detached binding's identity record (§8.6) doesn't come along: whatever loaded the thread since the detach, perhaps a terminal's client, is checked as an unknown identity (§5.5), and the attach is refused while another client holds the thread loaded. A thread the bridge's connection still holds from its own load is resumed (#830).

### 8.8 Session fork contract (issue #202)

`Capabilities.fork` defaults to false. An enabled backend implements
`fork_session(native_id, spec) -> SessionInfo`, creating an independent child at
its last completed native turn boundary without changing the parent. A turn that is no longer running has ended, whether it completed or a bridge restart or `!stop` interrupted it, so a fork copies it like any other; only a turn still running is left out (#227; DECISIONS, 2026-10-11, "The fork boundary"). The child
uses `spec.cwd`, inherited effective settings and fresh bridge context; core starts
its first prompt separately through the normal turn limit. A backend unable to
exclude an active partial turn refuses safely. No completed boundary also refuses.

For Codex 0.157.1, use `thread/fork` with `lastTurnId`, `cwd` and explicit settings;
native forks do not reliably inherit model, sandbox or effort (DECISIONS verification).
The Codex backend takes as boundary the parent's newest turn that is not `inProgress`
(`thread/turns/list`, §8.4); a running turn is never one (`lastTurnId` "cannot be in progress"),
and the fork itself freezes the boundary. The child's settings are the parent's effective ones
(the model and effort it resolved, and its sandbox) with the spec's explicit values on
top, and approval `never` (§7.6: a parent with another policy is refused): model, approval and
sandbox go on `thread/fork`, and all of them, effort included
(`ThreadForkParams` has none), on each of the child's `turn/start`, as the parent's turns send
theirs. A sandbox the parent runs with without having set it (from its start or
resume, or a later `thread/settings/updated`) goes on `thread/fork` only, where the server
builds the whole policy as for `thread/start`. The child also gets the bridge context as developer instructions and, as a
resumed thread does, on its first input (§8.4), and the identity policy of §5.5 in `config`. The
parent is only read: a closed parent is reopened as its own next turn would reopen it, and
nothing else is sent for it.
The workspace contract adds `prepare(..., base_commit=None)`: a specified commit
is used only for a new worktree, with ordinary discard-on-failure behavior. A local
fork snapshot must retain parent ancestry for merge-back; published snapshots stay
parentless. `WorkspaceManager.fork_base(ws, name)` builds it: the parent workspace selected as
for §10.7, committed with the parent's HEAD as parent under `refs/zab/forks/<name>` (never
pushed), keeping HEAD's version of any tracked file a snapshot would drop, so a merge-back never
deletes one; `prepare(..., base_commit=<that sha>)` then branches the fork's worktree from it. The `!fork` command (§7.11) drives this contract.

### 8.9 Pitfalls checklist

- Set websocket `max_size=None`. Resume with `excludeTurns: true`.
- Opt out of delta notifications, and never block the reader.
- The daemon's environment must not contain `OPENAI_API_KEY` or `CODEX_ACCESS_TOKEN`: an access token in the environment silently overrides the ChatGPT login. Give the daemon an explicit `PATH` in its unit file.
- `thread/start` with a `cwd` and a writable sandbox marks the project trusted in the user's `config.toml`. That is expected.
- Experimental methods (`thread/turns/list`, `thread/settings/update`, `excludeTurns`) need `experimentalApi: true` and may change between versions. Pin the version.
- Never call `thread/shellCommand` or `process/spawn`: both run unsandboxed with full access. `command/exec` is not used in Phase 1 either. §12.3 may reintroduce it later, restricted to a fixed allowlist of git argument vectors.

### 8.10 Side questions (`!btw`, issue #716)

`capabilities.side_question` is on. A side question (§7.13) is an ephemeral fork and one turn on
it, read-only, with approval `never`:

1. The boundary as for a fork (§8.8): the newest turn of `thread/turns/list` not `inProgress`;
   none refuses ("There is no completed turn to ask about yet."). A closed parent is reopened as
   its own next turn would reopen it.
2. A running turn can't be copied (`lastTurnId` "cannot be in progress"), so what it has done so
   far is told in words: `thread/items/list` for that turn (newest 50 items, `desc`), each a line
   (the user's messages and the agent's whole, a command or tool by its title, reasoning left
   out), the newest kept within 6000 characters, appended to the frame. Unreadable, it is left out.
3. `thread/fork` with `threadId`, `lastTurnId`, `ephemeral: true` ("should not be materialized on
   disk"), `excludeTurns`, the parent's `cwd`, `approvalPolicy: "never"`, `sandbox: "read-only"`,
   the parent's resolved model, the bridge context plus the frame (`SIDE_QUESTION_FRAME`) as
   `developerInstructions`, and a `config` that turns off what runs outside the sandbox
   (`codex-rs/core/config.schema.json` at rust-v0.157.1): `mcp_servers.<id>.enabled = false`,
   `plugins.<name>.enabled = false` and `apps.<id>.enabled = false` for every MCP server, plugin
   and app entry of the cwd's effective config (`config/read`), `apps._default.enabled = false`
   (connectors), `features.apps = false` and `web_search = "disabled"`. The feature flag drops
   the built-in `codex_apps` MCP server, which 0.157.1 registers for a ChatGPT sign-in while
   `features.apps` is on (its default), whatever `apps._default` says. A name with a `.`, which
   a dotted key can't address, refuses the side question. These tables are no typed field of
   `config/read`'s answer, so the bridge logs what it found (`side_question_config`, names
   only), and then checks.

   **Fail closed:** `mcpServerStatus/list` with the fork's `threadId` (`detail:
   "toolsAndAuthOnly"`). Any server whose `runtimeStatus` isn't `disabled` (connected,
   starting, not started, failed, unknown), or a listing that can't be read, refuses the side
   question before its turn, with one ⚠️ line naming the servers; the fork is unsubscribed. The
   states are logged (`side_question_mcp`).
4. `turn/start` on the fork: the question, with the frame in `<zab-context>` (§8.4's first-input
   fallback); `approvalPolicy: "never"`, `sandboxPolicy: {"type": "readOnly", "networkAccess":
   false}`, the parent's model and effort.
5. The answer is the turn's last agent message once it completes. A failed or interrupted turn is
   one plain line: the sign-in hint for `AUTH`, otherwise the words of §7.9 with the error's
   first line that isn't blank, redacted, or with the turn's status where there is none.
6. Then `turn/interrupt` if the turn still runs, and `thread/unsubscribe`, each best effort
   within 10 s of its own; the fork is forgotten, its stragglers (`thread/closed`) dropped.
   `thread/fork` and `turn/start` wait for their answer without the RPC's 120 s deadline, until
   a disconnect: should the side question give up first (its timeout, a shutdown), a fork or
   turn the server makes anyway is stopped and unsubscribed when its answer comes.

**What can still run.** Codex can't drop its built-in tools as Claude does. With that config,
what the fork's turn can reach is the shell and file-change tools, inside the read-only sandbox
without network: a command may read the workspace, but writes nothing and reaches nothing. MCP
tools, which run outside the sandbox, are gone with their servers, as are the plugins' tools
and hooks, the apps and web search; a fork whose MCP servers aren't all `disabled` for its
thread is refused before its turn (step 3), so none runs a turn with one, whatever `config/read`
reported. Hooks of the user's own `config.toml` still run, as for every turn. On top of that:

- **The fork's messages never reach the event stream** or the parent's bookkeeping. They go to
  the side question, routed by `threadId`.
- **An approval it asks for anyway is declined:** `decline` for a command or a file change, and
  JSON-RPC -32601 for any other request, also after the answer. It is never posted.
- **An item other than a user or agent message, a hook's prompt, reasoning, a plan or a
  compaction stops it.** A command, file change, tool call, web search or sub-agent ends the
  side question with `turn/interrupt` and the ⚠️ line "Codex reached for a tool … so the bridge
  stopped it". The item may have run by then, read-only.

**Verified** on the test VM with Codex 0.157.1 (DECISIONS, 2026-11-02, participant run
`20261102T044623Z-058db488`):
- the overrides are accepted. `config/read` reported the MCP servers, the fork's listing showed
  `lean-lsp` and `lmfdb` `disabled` and no `codex_apps`, and no `lean-lsp-mcp` was started for
  it;
- asked to run a command, write a file, run Lean code that writes one, or query the LMFDB, the
  turn answered each time without a tool, and nothing was written. So the tool stop wasn't
  exercised live: whether a read-only command runs before its interrupt lands stays
  unobserved (the sandbox keeps it read-only either way);
- the fork left no rollout, and the topic's next turn saw none of the questions;
- `thread/items/list` reads a running turn: asked mid-turn, the side answer named the `sleep`
  that the running turn was running.

## 9. Claude backend

The backend drives the unmodified `claude` binary through its documented headless mode. It must not use the Agent SDK, must not read or write credential files, and must not intermediate sign-in (see `docs/DECISIONS.md` D5).

### 9.1 Invocation

Each turn runs as one process:

```
env: CLAUDE_CONFIG_DIR=<account dir> (left unset for the default `~/.claude`, see §9.2);
     removed: the API-key, token and provider variables (ANTHROPIC_API_KEY,
     ANTHROPIC_AUTH_TOKEN, CLAUDE_CODE_OAUTH_TOKEN, ANTHROPIC_BASE_URL, CLAUDE_CODE_USE_BEDROCK,
     …), CLAUDE_CODE_EFFORT_LEVEL and the nested-session markers;
     set: the commit identity, ZAB_BOT and ZAB_SESSION (§5.5, §5.6),
     ENABLE_CLAUDEAI_MCP_SERVERS=false unless `claudeai_connectors = true`,
     CLAUDE_CODE_ENABLE_TODO_TOOLS=1 with `task_tools = true` (§9.4),
     CLAUDE_CODE_MCP_STARTUP_WAIT_MS=30000 (below), and
     CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1 (below)
cwd: <workspace>
claude -p --output-format stream-json --verbose --permission-prompts none
       (--session-id <uuid> | --resume <uuid>
        | --resume <cut copy> --fork-session --session-id <uuid>)      a fork's first turn, §9.3
       [--input-format stream-json --replay-user-messages]              steer = true, §9.7
       [--permission-mode <mode>] [--model <model>] [--effort <level>]
       [--allowedTools <…>]
       [--disallowedTools [<the account's tools>] <…>]       unless `claudeai_connectors`, below
       --append-system-prompt "<Appendix A.1>"
       --settings '{"autoMemoryDirectory":"<account dir>/zab-memory/<zab session id>"
                   [,"attribution":{"commit":""}]       the memory below; with a commit identity, §5.5
                   [,"isolatePeerMachines":true]}'      unless `claudeai_connectors`, below
stdin: the turn's text (UTF-8), then EOF; with steering, one stream-json line per message (§9.7)
```

- **Start the process in its own session and process group** (`start_new_session=True`), so that stop and shutdown can kill the whole group. What the CLI moves out of it, a background command in a session of its own, is ended as §9.6 says.
- **Scrub the API-key variables, always.** In `-p` mode an `ANTHROPIC_API_KEY` in the environment takes precedence over the subscription login. Phase 1 has no API-key mode for Claude.
- **Wait for the MCP servers (#1095).** With stream-json input Claude Code 2.1.311 sends a process's first request without waiting for the MCP servers to connect, so a turn, a new process, started without lean-lsp's tools, and the conversation recorded their removal and return: about 2.4k tokens of cache write a turn (#1094). `CLAUDE_CODE_MCP_STARTUP_WAIT_MS=30000` makes it wait until no server is still connecting, a failed one included, for at most 30 s, the CLI's own connect limit. The variable is undocumented, so its behaviour is checked at every pin bump (DECISIONS, #1095's row; `tests/live/test_claude_mcp_wait_live.py`). The model check (below) runs without it; `!btw` (§9.10) waits like a turn. A server that hangs therefore holds up every turn's start, since each turn restarts it, so the bridge logs one warning per process at its first `system/init`: the time since the spawn and each server of `mcp_servers` whose `status` is neither `connected` nor `disabled` (`pending`, `failed`, `needs-auth`, or another), by name and status only, never its configuration (`claude_stream.mcp_not_connected`, #1106). For example: `claude: turn <id>: MCP servers not connected at init (30.2 s after spawn): lmfdb=pending`.
- **A session goes on after a sign-in with another account (#1939).** By its changelog, Claude Code 2.1.358's `claude -p` stops before it continues a session that began on another account or on an API key ("rolling out", so perhaps not on every account at once), where 2.1.311 went on. Each topic from before such a sign-in, by `!login` or at a terminal, would then fail at its next message. `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` lets it continue, as before; it is set in every `claude -p` of zab's, whatever the bridge inherited, and not `--allow-account-switch`, the flag for the same, which an older CLI refuses. The changelog names the variable, but the documentation's list of environment variables doesn't (read on 2026-12-27), so look at it again at every pin bump. Claude Code's messages keep one exception, which this variable isn't known to lift (read in 2.1.337's code, whose words 2.1.358 has too): where an organization keeps conversations for a limited time, its sessions don't go on under another organization's sign-in, nor others' under its own. There the topic's turn fails, with Claude Code's reason, and a new topic starts a new session.
- **The account's cloud sessions stay out (#1943),** as its claude.ai connectors do and for their reason: others than the VM's owner can ask its agent, and `bypassPermissions` asks nobody. Unless `claudeai_connectors = true`, a turn and a `!btw` have six rules in `--disallowedTools`, before what `disallowed_tools` adds. `mcp__claude-code-remote` covers every tool named as that server's: in Claude Code 2.1.358 that is `mcp__claude-code-remote__list_events`, which reads the messages, tool calls and output of any of the account's cloud sessions, and which neither `ENABLE_CLAUDEAI_MCP_SERVERS=false` nor `disableClaudeAiConnectors` removes. `RemoteTrigger`, there in 2.1.311 too, lists, creates, changes and runs the account's cloud scheduled tasks and reads their runs; without it Claude Code's skill `schedule` can't make one from a topic, and `skillOverrides` in `--settings` hides that skill, by its alias `routines`, so that a person's own skill named `schedule` stays; one named `routines` is hidden too. Their own `skillOverrides` stay in force beside it. To `/schedule` in a topic Claude Code then answers itself, `Skill "schedule" is disabled via skillOverrides. Remove the override from your settings to run it.`, though the override is zab's. `Agent(isolation:remote)` refuses a sub-agent that would run in a new cloud session, where Anthropic offers that; `Agent` itself stays. `ShareOnboardingGuide`, on Team and Enterprise plans, puts the workspace's `ONBOARDING.md` at a link for the organization, or deletes such a guide. `SavePlugin` and `PublishPlugin` send a plugin's folder to the account or its organization once the person has said yes, which nobody can from Zulip. Claude Code would refuse them anyway, but its refusal quotes the question to the person, and that names the account's organization, for a personal plan with the owner's e-mail address in it: the notice of the denial (§9.4) and the agent's own answer would show it to the topic. `SendMessage` stays too, since a turn writes to its own sub-agents with it, but by a session's id it could also put a message into one of the account's sessions in the cloud or on another machine. `isolatePeerMachines` makes Claude Code ask before that, in `bypassPermissions` too (its documentation), and `--permission-prompts none` then refuses it. The model check (below) has no built-in tool. The documentation names no setting that removes the first two, so look again at every pin bump which tools of the account `system/init` lists, and whether a new one's question names the account. The rules bind zab's own processes, not a `claude` that the agent starts from its shell.
- **Auto memory per topic (#1113).** Claude Code keeps auto memory (`MEMORY.md`, loaded into every session's system prompt, and the notes beside it) per canonical repository, so every topic of one repository, each in its own worktree, would read and write the same notes. Each session gets its own directory instead, `<account dir>/zab-memory/<zab session id>` (the native id for a session without a zab id; an id that is no canonical uuid, either one, is hashed into one), outside the worktree, so it is never committed or served. A restart, a reopen and a resume keep the zab session id, so the topic keeps its memory; a new session in a topic, after `!detach` (`!new` starts none where the bot has a session, §4) or by `!attach`, starts with an empty one, and so does a session that a reopen moves to another account's directory. A fork (§7.11) starts with a copy of its parent's, as it does with its conversation and files, and the two then diverge. The memory directory and the commit attribution go in one `--settings`, never two flags. Claude Code 2.1.311 takes `autoMemoryDirectory` from `--settings` and allows writes there without a prompt under `--permission-prompts none`, in `bypassPermissions`, and in `dontAsk` with no allowed tools, also with `sandbox.enabled` set but the sandbox's helpers (`socat`) not installed, which governs Bash, not the Write and Edit tools the memory uses (DECISIONS, #1113's row). The agent can still read another topic's directory; it doesn't by default. The repository's shared directory of earlier versions is left as it is.
- **Settings (§7.9).** `--effort` takes `low`, `medium`, `high`, `xhigh` or `max`. The CLI silently ignores any other value, and `CLAUDE_CODE_EFFORT_LEVEL` overrides the flag, so the backend validates the level and scrubs that variable (DECISIONS, 2026-10-04).
  - `--model` takes one of the CLI's aliases or a full `claude-…` name.
  - Before a new model is stored, the backend tries it with one short turn: `claude -p --no-session-persistence --tools "" [--model M]`, in a fixed empty directory, on the session's account. A reset is checked with `--model default`, as its turn runs (§7.9). A model the account can't use is refused: a missing one (404, "There's an issue with the selected model"), or one that needs usage credits there (#1077: a failed result whose text starts with a name, such as a model family and version, then "requires usage credits", other than fast mode's, as Claude Code 2.1.311 answers `claude-fable-5-2` on an account without them), whose refusal quotes the CLI's sentence. Any other failed answer, a 429 limit reached among them, is one the check can't tell from the model. Claude Code 2.1.312 (read, not run; 2.1.311 and 2.1.358 not checked for this) also writes the credits sentence for some 429s that carry a usage window, which passes; the kept answer (next item) then lasts until a restart or a `!login`, and `!model` checks again. Otherwise the check's `system/init` gives the resolved name and `per_turn_effort_active`, which is false for a model that takes no effort. The backend goes by that flag, never by a list of models: on Claude Code 2.1.283 and 2.1.289 `haiku` named `claude-haiku-4-5-20251001`, which takes none (DECISIONS, 2026-10-04), and on 2.1.311 it names `claude-haiku-5-5`, which takes one (#1065).
  - So is the model a new session was created with, a configured default above all, at the core's first settings for it (§7.9, #1074), but once per account and model in the bridge process: the answer is kept when the check could tell, the model available or not, so that only the first new session waits for it. An effort the model takes none of is refused there, not cleared, so that the core clears a configured effort and refuses `!new --effort` (§7.9). A check that couldn't tell (network, usage limit, timeout) accepts the model, as at `!model`, and is not kept. A completed `!login` drops the account's kept answers; a sign-in at the terminal doesn't, until the bridge restarts.
  - The `TurnStarted` sent at spawn names the model zab expects (#1085), chosen when the turn starts, so a `!login` completed before its spawn doesn't change it: the model named by the last `system/init` of the most recent turn in this bridge process that meets all of the conditions below; else the argv's `--model`, as after a restart; else none (`model default`, the agent's own).
    - Its init named a model, and the turn didn't fail on it.
    - The session's model was the same at the turn's end as at its start, and hasn't changed since.
    - The turn began after the account's last completed `!login`. A turn that began before one is excluded, even when its init came after the sign-in.
  - Each turn's `system/init` repeats `TurnStarted` with the model it resolved, which replaces it when it names one (Appendix B.2 amendment). A turn that still fails on its model says so, as an `other` error with the CLI's sentence when the model needs usage credits, never `usage_limit`, and points to `!model`.
- **stdout** is newline-delimited JSON. Parse each line independently; log non-JSON lines and otherwise ignore them.
- **stderr**: keep the last 100 lines per turn for classifying errors (§9.4) and for the log, but for the CLI's `[claude-code:unrecognized_model]` warning, which is no reason for anything (#1565; the raw log has that line's length, as any stderr line's, and never its text).
- Checked on the pinned version (DECISIONS, 2026-09-27):
  - `--output-format stream-json` requires `--verbose` in `-p` mode.
  - `--session-id` accepts a UUID the caller chooses.
  - `--resume` reuses the session id unless `--fork-session` is given.
  - The permission modes are `acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk` and `plan`.
  - `--effort <level>` exists, with the levels above.

### 9.2 Accounts

- `accounts` maps a name to a `CLAUDE_CONFIG_DIR`. A session records its account at creation.
- For the CLI's default directory, `~/.claude`, the backend does **not** set `CLAUDE_CONFIG_DIR`: with the variable set, the CLI keeps its global config in `<dir>/.claude.json` rather than `~/.claude.json`, so bridge sessions would not see the MCP servers, settings and onboarding state of the interactive `claude` on the same machine (the workshop VMs). Any other directory is passed as before.
- Session transcripts live under that account's directory, so a session can only be resumed with the same account in Phase 1. Moving a session between accounts is M4 (§18).
- **Claude Code deletes a transcript 30 days after its last use** unless its settings say otherwise (`cleanupPeriodDays`): any `claude` of that account does it, a turn's or a terminal's, seconds after it starts if none has within a day. The topic's next message then starts a new conversation. Its agent keeps the topic's files and its own memory (§9.1), which the deletion leaves, and can read the topic's messages with `zab history`. On a workshop's VM the managed settings set 3650 days (#1811): the image and the first boot write them, and every release rollout gives them to a VM without (`workshop/admin/README.md` §2, step 2). On your own machine, set the key in `~/.claude/settings.json` if topics there rest longer. Codex 0.177.3 deletes no rollout by age or by number.
- The card shows the terminal resume command: `cd <workspace> && CLAUDE_CONFIG_DIR=<dir> claude --settings '{"autoMemoryDirectory":"<dir>/zab-memory/<zab session id>"}' --resume <uuid>` (without the variable for the default directory), shell-quoted. The `--settings` gives a session resumed by hand its topic's own memory (§9.1, #1113), and only that: the commit attribution is off in a turn because the bridge sets the agent's identity, which a terminal doesn't. A session listed for `!attach` has no zab session yet, so its listing's command has no `--settings`; the card of the attached session has it. It carries a warning not to resume the session in a terminal while zab is using it; the two copies of the context would diverge.

### 9.3 Session ids

- For the first turn, zab chooses a UUID and passes `--session-id`. Later turns pass `--resume <uuid>`; one that finds no transcript passes `--session-id` with the same UUID again (§9.8).
- The backend reads `session_id` from the `system/init` event and from the `result` event. If it differs from the stored id, emit `SessionChanged(session_id=<old>, new_session_id=<new>)`; the core updates the store.
- Never pass `--fork-session`, except for a fork's first turn (`!fork`, #202, §8.8): `--resume <cut copy> --fork-session --session-id <child>`. The copy holds the parent's transcript up to the size it had when its running turn started (all of it when idle), with the parent worktree's paths pointing at the child's, under a fresh id derived from the child's. It is deleted once the child has its own transcript. The parent's transcript is never written. The child's auto memory starts as a copy of the parent's (§9.1).

### 9.4 Event mapping

| stream-json event | Contract event |
|---|---|
| `system` with subtype `init` | `TurnStarted(turn_id)`. The turn id is generated in `start_turn()` before the process starts, as `<session uuid>:<uuid4 hex>`, so it stays unique across bridge restarts. Also record the model and permission mode. The turn's model is the first `init`'s, whatever a later loop's names |
| `system` with subtype `model_refusal_fallback`, without `scope: "local"` | No event of its own: why Claude Code goes on with `fallback_model`, its safeguards having flagged the conversation as `api_refusal_category` (issue #1941). `scope: "local"` is a sub-agent's, or Claude Code's own side question's |
| `assistant` of the main loop, or a later `init`, that names another model than the turn's | A repeat of `TurnStarted` with `moved` (B.2), once for each such model, and again if the reason comes later. Names are compared by family and version, without a `[1m]`, a date or a provider's prefix; where one has none, as an alias, `<synthetic>` or a gateway's own name, nothing is said. Claude Code keeps the other model for the rest of the process; the next turn asks for the topic's again (§7.9) |
| `assistant`, `text` content block | `ItemCompleted(AGENT_MESSAGE, text)`: commentary during the turn |
| `assistant`, `tool_use` block | `ItemStarted`, with the kind chosen from the tool name (below) |
| `user`, `tool_result` block | `ItemCompleted` for the matching `tool_use_id`; status `FAILED` if `is_error` is true |
| `user` with `isReplay`, the echo of a steer's uuid (§9.7) | `ItemCompleted(USER_MESSAGE)` with the steer's `client_id`: the model took it in (issue #654). Once per steer: a `result` that lists the steer in `user_message_uuids` without its echo reports it too. The prompt's echo is no event |
| `assistant`, `tool_use` of `TodoWrite` (older versions), `TaskCreate` or `TaskUpdate` (2.1.283) | `PlanUpdated`, from the todo list (`content`, `status`) or the tasks (`subject`, `status`; DECISIONS, 2026-09-27). Claude Code 2.1.311 offers neither in `-p` for current models (66 tools against 2.1.283's 70, #1065), so the plan stays empty. `[backends.claude] task_tools = true` sets `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` in turns and `!btw`, which brings the task tools back on 2.1.311, as deferred tools that the model loads with `ToolSearch` (DECISIONS, 2026-12-05: #1065's live checks L6a and L6b); off by default |
| `result` | `TurnCompleted`. `final_text = result`. Status is `COMPLETED` unless `is_error` is true or the subtype starts with `error`, in which case it is `FAILED`. The turn's usage and `total_cost_usd` go into `TurnCompleted.usage`, which is per turn. The backend also emits `UsageUpdated` with a running total kept in memory; the core falls back to summing per-turn usage after a restart. A non-empty `permission_denials` produces one warning `Notice` for all of the result's denials, in plain words (Appendix B.4, issue #677): Claude Code, the program Claude runs in, blocked them under its safety rules; they needed approval, which can't be given from Zulip, so they did not run; Claude was told and can carry on. A line follows for each denial, in a code span: a `Bash` call's command, its start as in item titles, or else `Tool(title)`. When the denied call's `tool_result` (the same `tool_use_id`, `is_error`) holds `What required approval: `, Claude Code's reason comes under it: the first two lines after that, NULs dropped and redacted, on one line, cut after a word at 300 characters and then, if it was cut, back to the end of its last whole sentence when it has one. A result that lists a denial a previous result of the process reported does not report it again. |
| process exits without a `result` | `TurnCompleted(FAILED)`, with the error classified from stderr: login or 401 → `AUTH`; "overloaded" → `NETWORK`; "usage limit" or "rate limit" → `USAGE_LIMIT`, with the reset time parsed if present; a full context window → `CONTEXT_WINDOW`; a connection error, a 502, 503, 504 or 529 → `NETWORK`; otherwise `OTHER` (`classify_error`, which a failed `result` goes through too, with the API-error message's `error` code). A busy service is `NETWORK` whatever its code: also "(not your usage limit)" and "experiencing high load", which the CLI sends as `rate_limit` (#1565). A failed `result` whose text is blank or missing is read from the API-error message's text. Where the text, or a limit's code beside a text, reports a limit or a full context, stderr is read for a sign-in failure or the refresh race alone. "Usage credits required for 1M context", which the CLI sends as `rate_limit`, is `OTHER`: nothing resets. An API error counts until a later one with a code replaces it, or until the model answers again: a main-thread record that is no error and names its model. The last user text, shown after `claude reported …`, is never read for the kind (#1565) |

**OAuth refresh race.** The access token may have expired while another `claude` process holds the OAuth refresh lock, or exited holding it. The CLI then fails the turn with an API error that it calls transient (`error: "server_error"`, "Failed to refresh OAuth token: another Claude Code process is refreshing it or exited mid-refresh…"). The account is still signed in, so the error is `BACKEND_UNAVAILABLE` with retry advice, never `AUTH`. The CLI reports the loss only when the lock went untouched for 7.5 s: its holder is gone, and the lock stays until it is stale, 60 s after its last touch (a live holder's new token is picked up instead; DECISIONS, 2026-10-18). A turn that fails this way before any item or plan step runs again in a new process, at most twice, resuming the session: 2–5 s later, then no sooner than 54 s after the first loss, when that lock is stale for sure. The core sees one turn (DECISIONS, 2026-10-14). If every try loses, it posts the error's one plain sentence, without the kind word.

**The bridge's own `auth status`.** The doctor (§13.1; `!status` and `!vm` ask it) runs `claude auth status`, which may refresh the token too. It never runs for an account while one of that account's turns is starting, from the turn's start to the model's first answer, retries included: the doctor gives the last answer, with its age, instead. A turn waits for a running `auth status` of its account, at most 15 s, before its process starts. `auth status` runs to its end even when the doctor's caller stops waiting. On its own 30 s limit it gets SIGTERM, and SIGKILL 10 s later: on SIGTERM the CLI runs its own shutdown, waits up to 2 s for a refresh it holds, and exits within a failsafe of at least 5 s, and the lock library's exit handler removes the lock at that exit. A SIGKILL mid-refresh leaves the lock behind for a minute (#450).

Tool name → `ItemKind`:

| Tool | Kind | `title` |
|---|---|---|
| `Bash` | `COMMAND` | the command |
| `Edit`, `MultiEdit`, `Write`, `NotebookEdit` | `FILE_CHANGE` | the file path |
| `Read`, `Grep`, `Glob`, `LS` | `TOOL_CALL` | `Read <path>`, `Grep <pattern>`, and so on |
| `WebSearch`, `WebFetch` | `WEB_SEARCH` | query or URL |
| `Task`, `Agent` | `SUBAGENT` | description |
| `mcp__<server>__<tool>` | `TOOL_CALL` | `<server>.<tool>` |
| anything else | `OTHER` | the tool name |

The event shapes were checked against fixtures recorded with the pinned version (§15.2; DECISIONS, 2026-09-27, "Event shapes").

### 9.5 Permissions

- Headless mode cannot ask. The permission mode is chosen per backend, project or session through the `approval` setting. The backend always passes `--permission-prompts none`, which makes the CLI deny anything that would have prompted instead of hanging the turn.
- On dedicated machines (workshop VMs, a machine kept for the agents), use `bypassPermissions`.
- Elsewhere, use `dontAsk` together with `allowed_tools`, whose default for this mode is `["Read", "Glob", "Grep", "Edit", "Write"]`: reads and edits are allowed, and every other tool call that would have prompted is denied. (Commands the CLI classifies as safe, such as `echo` or `ls`, never prompt and still run.) Denials surface as a `Notice` after the turn, and the owner can widen `allowed_tools` in the config. Allowing an interpreter (`python`, `gp`, `bash`, or the `Bash` tool as a whole) amounts to allowing everything, so on a personal machine the real protection is a separate user account, not the allowlist. `acceptEdits` restricts nothing in headless mode on Claude Code 2.1.283 (`docs/DECISIONS.md`).
- Interactive approvals through a permission-prompt MCP tool are Phase 2 (§18.2), and would need the core's side of them again (§7.6).

### 9.6 Stopping and shutdown

`interrupt`:

1. Send SIGINT to the process group.
2. Wait 5 s, then send SIGTERM.
3. Wait another 5 s, then send SIGKILL.
4. Emit `TurnCompleted(INTERRUPTED)`.

The transcript up to that point stays in the session file, and the next turn resumes from it. On bridge shutdown, the running Claude process groups are terminated the same way. A turn whose task is cancelled, as at the event loop's teardown, is stopped by the same steps, with 1-s waits. One cancelled while its prompt is still being written (a prompt larger than the pipe; the write counts as done only once all of the prompt is in the pipe) is frozen first: SIGSTOP to its group, and what of the prompt isn't in the pipe yet is dropped, so that the CLI takes in neither the cancelled turn's whole prompt nor, from an end of input, a prompt cut short. The read before the signal then sees the CLI's group hold still, though not what runs in other sessions, and the frozen group, which can act on neither SIGINT nor SIGTERM, gets SIGKILL at once (#1389). A cancel once all of the prompt is in the pipe freezes nothing, nor does one that finds the CLI already exited and reaped: what is left of its group is stopped by the steps above. No signal goes to the group's id once a check before one has seen in `/proc`, by the start time, that it names another process: nothing of the turn's group is left then, and the turn signals that id no more (#1389).

**What the CLI started outside its group** (#1276). Claude Code 2.1.311 runs a background command in a session of its own, which no signal to the group reaches. When the CLI exits by itself, SIGINT's way included, it stops such commands (#1065's live check L7). When a signal kills it, its cleanup never runs, and they go on while the bridge runs. That happens after a stop that needed SIGKILL, or when the kernel's OOM killer takes `claude` itself (`OOMPolicy=continue`, §13.3).

So while a turn's CLI runs, the backend records its descendants that are in a session other than the CLI's (`claude_shells.Shells`). It reads them from `/proc`, at the stream's `init`, `task_started` and `background_tasks_changed`, every 2 s from the CLI's spawn until it exits, whatever the stream says, and before each signal of a stop. Claude Code 2.1.337 runs a foreground command in a session of its own too, and tells of it only about 3 s after its start, with a `task_started` whose `is_backgrounded` is false. In one run of live check F1 on the test VM, 2.1.311, then the pin, ran the command's shell in a session of its own too, outside the CLI's group and session, and a `task_started` came 3.08 s after the `tool_use`; its `is_backgrounded` wasn't recorded (#1340; DECISIONS' verification log). The reads run on two threads of their own, which every turn shares (#1389), and neither the stream nor a stop waits more than 1 s for one (`STOP_SCAN_WAIT_S`): one still queued behind other turns' reads finishes in the background, and the cleanup comes after it. Each read counts only if the CLI's pid still names the process spawned, by the start time read at the spawn, before the read and after it: what is ended is what a read completed while the CLI lived has recorded, so 2 s is the reads' interval, not a bound on what is missed, and a read held up until the CLI's death records nothing. Once the CLI has gone, if a signal killed it (a negative exit code), the backend ends each recorded session that still runs: SIGTERM to every process in it, then SIGKILL 2 s later to what is left. Each signal goes through a pidfd, once the process's session and start time have been read again, so it never reaches a pid's next owner. It logs a warning with the counts, including any process still running at the end. Every process of such a session descends from its leader, the CLI's descendant, so nothing else is reached; a `zab job` runs under the user manager, outside it (§7.14).

A session counts as the one recorded only while a process seen in it lives with the start time it had, since a session id can't be taken by a new session before then. A session none of whose seen processes is left, as when the last of them forked a worker and exited, is not signalled; its processes are counted as still running in the warning. Not covered, whoever sends the signal: a command that no completed read saw before the CLI died, as one started less than about 2 s before a signal from elsewhere, unless a stream event announced it, or one whose reads before a stop's signals all stayed queued behind other turns' reads; a process that left the CLI's process group but stayed in its session (`setpgid`); one that left the CLI's tree, as a daemon's double fork does, before a read saw it; and a machine without `/proc`, where nothing is recorded. Nor is a bridge killed outright between a cancel's SIGSTOP and its SIGKILL, at most about a second later: the CLI it froze stays stopped until something else ends it, as `zab.service`'s cgroup sweep does on a VM (below).

On a VM, a bridge restart, its crash and the watchdog need none of this. `KillMode=mixed` SIGKILLs every process left in `zab.service`'s cgroup once the bridge's main process has gone, whatever its session (checked with systemd 255; DECISIONS, #1276's row).

A background sub-agent runs in the turn's process group, and the turn runs until the sub-agent ends (§9.7): `!stop` stops it with the turn. The backend has no `stop_subagents` (`capabilities.stop_subagents` is off): with no turn running, nothing of a Claude session is left to stop, and `!stop` answers "No turn is running" (§7.7, #847).

The process group id of a running turn is reported to the core, which stores it in `turns.pgid`. After a crash, the core uses it to kill orphaned groups (§7.8.1). The backend reports it through `TurnStarted.pgid`.

### 9.7 Follow-up messages

With `[backends.claude] steer = true`, the default (D25; the key was added off by default in the amendment of Fri Oct 9, issue #36), a turn takes its prompt as `--input-format stream-json` and keeps stdin open, `capabilities.steer` is true, and a message that arrives during the turn is written to stdin (↪️). stdin closes once the CLI has taken in every message written (`--replay-user-messages`) and no waited background task runs, a sub-agent or a command (below); later messages are held (§7.5). The texts of all the turn's results are posted in order (DECISIONS, 2026-10-09), also when a later loop fails on sign-in: the `!login` line follows them in a message of its own (§4.6, #1329), and that loop's own text, if it had any, comes with them, never the CLI's error.

**A background sub-agent** (the Agent tool with `run_in_background`; `background_tasks_changed` lists it as a `local_agent` task) outlives the `result` of the loop that started it: the CLI waits for it, and its notification starts a further loop with its own `result` (DECISIONS, 2026-10-25). Until then stdin stays open (#660), so a message sent meanwhile gets a loop of its own and is answered before the sub-agent ends. While only a sub-agent keeps the turn going, stdin closes 10 minutes after the last `result`, and then the CLI's own wait applies: 2.1.283 waits another 10 minutes at most by default, then stops the sub-agent (DECISIONS, 2026-11-05). **A background command** (the Bash tool with `run_in_background`; a `local_bash` task) of the main thread is waited for too, and longer. Claude Code 2.1.311 holds a `-p` run open until such a command ends or reaches its background time limit, whatever stdin does, and its idle ceiling (`CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`) never stops one (DECISIONS, 2026-12-05: #1065's live checks L3 and L3b). The limit is the command's `timeout`, which the agent may set up to 2 hours (the maximum the CLI's Bash tool states, and R4's agent set one unprompted), else a default: 600 s with stdin closed from the start (steering off), 30 minutes with steering on (R4b, measured; the CLI enforces it with stdin open, R2). Either way the CLI then sends a `task_notification` (`completed`, or `stopped` "…after reaching its background time limit") and runs a loop of its own, in which the agent answers for the command; 2.1.283 stopped it 5 s after stdin closed. So stdin stays open for as long as one runs, and a message sent meanwhile gets a loop of its own instead of waiting for the command (Drew, Dec 5: #1065's option 1): closing it sooner would not end the turn, only hold the message to its end, as a first version's 600-s close did in L3b. The turn holds its slot and shows ⏳ Working until the command ends: the answers of its loops show as the status message's notes meanwhile, and are posted together at the turn's end, with steering on or off (below). Once the CLI reports the last command's end, its notification's loop closes stdin at its `result`; 2 hours 10 minutes after the last `result` stdin closes anyway, a backstop for a CLI that never reports: past the longest limit a command can have, since it starts before its loop's `result`. The backstop ends only the bridge's input into the turn. A stop with no loop after it, a main-thread `task_notification` `stopped` or `killed` after the last `result`, gets the note that a background job was stopped, as 2.1.283's 5 s kill of a sub-agent's command does (`subagent_background_quick`); a turn stopped by `!stop`, under which the CLI reports its command `stopped` as it exits (L7), gets no such note. A command a sub-agent started is not waited for: the CLI stops it at the end, and the answer says that a background job was stopped. 2.1.283 marks one `owned_by_subagent` in its `task_started`, and 2.1.311 does so and gives it a `parent_task_id` in the task list as well (L5). Work meant to outlive the turn is a background job (§7.14), outside the turn's process group, and the agents' instructions point Claude to `zab job` for any command longer than a few minutes. Two other tools of 2.1.283 don't fit `-p` (#655 V4): `Monitor` holds the turn open until its event, then wakes the agent within the same turn, and `ScheduleWakeup` never fires, since the process has exited. The agents' instructions steer Claude away from `ScheduleWakeup` under zab, and from `Monitor` for waiting on a job or on anything longer than a few minutes; what bounds a `Monitor`'s wait under `-p` is **VERIFY**, #655 V4. `!stop` signals the turn's process group, which holds its sub-agents too, and a turn stopped after one of its `result`s is `INTERRUPTED` (§9.6).

With `steer = false`, `capabilities.steer = false` and a turn runs as it did before steering: the core holds messages that arrive during a turn and coalesces them (§7.5). A turn can still end in several `result`s, since the CLI waits for a background sub-agent or a main-thread command with stdin closed too, and its notification starts a loop of its own (above). The backend then sends one `TurnCompleted`, once the process has exited, with the texts of all the turn's results in order, as with steering on, so every answer is posted, in order, at the turn's end (#1271; the core took the first `result`'s alone before), a later loop's sign-in failure included (above). Its usage is the process's, summed as with steering on, and a turn stopped after one of its `result`s is `INTERRUPTED` in both modes.

### 9.8 Attaching existing sessions

- `list_sessions(cwd)` reads the transcripts `<config_dir>/projects/*/*.jsonl` of every configured account, newest first, each session once, and keeps those whose recorded cwd is this one. The CLI names a project directory after its cwd, but lossily: every character other than an ASCII letter or digit becomes `-`, and a long path is cut and given a hash suffix that can't be reproduced (DECISIONS, 2026-10-02, "Encoding of the cwd … corrected"). So the backend finds a session's transcript by its id (`projects/*/<uuid>.jsonl`), and uses the encoded name only as a first guess.
- `!attach` without an ID lists the sessions that §8.7 says, a topic's worktree's too (#1777). For each session it shows the id, a person's first message (80 characters) and the modification time.
- `!attach <uuid>` binds the session and posts a recap: a person's last message and the last assistant text, read from the JSONL file.
- **A person's message** is a prompt, or a message Claude Code took in later, between two loops or during a tool call. Claude Code writes records of its own in the same shapes: a background task's notification, a reminder, a compaction's summary, and a command that it runs itself (`/compact`, or a terminal's `!` command), with its output. Neither the list nor the recap shows those (#1772). A slash command that starts a loop (`/review main.tex`) is a person's message, shown as typed. The record's own fields tell them apart (DECISIONS, 2026-12-23), or its form where it has none: such blocks and no other word. So a message that quotes one is shown. A session without a person's message has none in either.
- **A transcript that is gone** (#1811). Claude Code deletes one older than `cleanupPeriodDays`, 30 days by default, in a sweep after a start, at most once a day. Each start of a turn's process looks for the session's transcript. Without one the turn starts a new conversation under the same id (a fork before its first turn, from its cut copy, §9.3), and if a turn of the native session has completed, in this topic or in one it was detached from, it says so:
  - Claude's prompt starts with the note of Appendix A.4;
  - the turn's status message has a line for the user (Appendix B.2); no message is added. The next turn resumes the new transcript and says nothing; if this one was stopped before it left any, it says the same again.

  The core, which knows of the completed turn, gives the note with the input (`UserInput.if_lost`); the backend, which sees that the transcript is gone, uses it and says so (`TurnStarted.lost`, kept as `turn_lost:{native turn id}`). A session without a completed turn says nothing: its first turn may never have run, and the store can't tell whether a stopped or failed one left a transcript, nor whether an attached session or a fork without a turn of its own here has lost one. Neither text says why the transcript is gone, which zab doesn't know.

### 9.9 Pitfalls checklist

- Scrub the API-key environment variables (§9.1).
- `-p` mode runs hooks and MCP servers from the user's settings, as usual. Interactive-only tools (questions to the user, plan approval) are unavailable.
- A login can expire while unattended. Map "Login expired", "Failed to authenticate", "Invalid bearer token" or HTTP 401 to `AUTH` (#1439), as well as the API-error message's sign-in `error` codes (`authentication_failed`, `invalid_api_key`, `unauthorized`). The fix is to run `claude` on the machine and `/login`; tokens from `claude setup-token` are an alternative for headless machines.
- Kill process groups, not just the PID, so that no orphaned tool processes are left behind.

### 9.10 Side questions (`!btw`, issue #716)

`capabilities.side_question` is on. A side question (§7.13) is one process, in the session's
workspace, on its account:

```
env: as a turn's (§9.1), its claude.ai connectors and the MCP startup wait
     (`CLAUDE_CODE_MCP_STARTUP_WAIT_MS`) included, without the commit identity,
     ZAB_BOT and ZAB_SESSION
claude -p --output-format stream-json --verbose --permission-prompts none
       --resume <session> --fork-session --no-session-persistence
       --permission-mode dontAsk
       [--model <model>] [--effort <level>] [--allowedTools …] [--disallowedTools …]
       [--append-system-prompt <context>]                         all as the session's turn
       --settings '{"disableAllHooks":true,"permissions":{"ask":["*"]},
                   "sandbox":{"autoAllowBashIfSandboxed":false},
                   "autoMemoryDirectory":…[,"attribution":…]
                   [,"isolatePeerMachines":true]}'                      as the turn's, §9.1
stdin: the frame (`SIDE_QUESTION_FRAME`), then the question
```

- **What it sees.** The session's transcript as it is, resumed and never saved: every ended turn,
  and the running turn's progress, its tool call in flight reading as never returned. The
  transcript and the running turn are untouched, and a half-written last line is skipped. A fork
  whose first turn hasn't written its own transcript is asked from the cut copy it starts from
  (§9.3). A session whose first turn still runs has no ended turn: refused, as is one whose
  transcript is gone (§9.8): "Claude has no completed turn on record here to ask about yet."
  (DECISIONS, 2026-11-01.)
- **When another model answered** than the one it asked for, as a turn's can (§9.4), the answer
  ends with an information note that says so (§4.9, issue #1941).
- **What it can do.** Answer, with every tool call refused, as far as tested on 2.1.311
  (DECISIONS, 2026-11-21). The ask rule `*` makes every tool use ask for approval, and the
  permission mode `dontAsk` (and `--permission-prompts none`) refuse what asks: the model gets
  the refusal as the tool's result. The side question's own mode, not the session's: in `auto`
  a server-side classifier reviews what would ask. Claude Code's sandbox would allow a sandboxed
  Bash command without asking, ask rule or not, wherever a settings file turns the sandbox on
  and its helpers are installed; `autoAllowBashIfSandboxed: false` turns that allow off. These
  `--settings` take precedence over the user's and the workspace's settings files. What was
  tried: each of the 24 tools a session had, refused, or stopped first at its own input check
  with nothing to act on (NotebookEdit, TaskStop, CronDelete, ExitWorktree), with the
  user's and the workspace's settings files allowing every tool, setting `bypassPermissions` as
  their default mode, adding directories, turning the sandbox and its allow on, and adding a
  hook that allows; and Bash's read-only commands, reads in the working directory and in Claude
  Code's own directories, and WebFetch to its preapproved domains. Claude Code may have allow
  paths not tried; a move of the pin tries these again. Not tried either: managed settings
  (`/etc/claude-code/managed-settings.json`), which outrank `--settings`, and which on the
  fleet's VMs a turn could write, the agent having `sudo` without a password; whether a managed
  `autoAllowBashIfSandboxed: true` or `allowManagedPermissionRulesOnly` beats the side
  question's settings is unknown. Nor plugins and their hooks, or a real auto-mode classifier. `disableAllHooks` keeps the user's and
  the workspace's hooks from running for a process that is no session of its own.
- **What it starts.** As a turn's process does, it starts the MCP servers a turn of the session
  would, and connects to the account's claude.ai connectors when `claudeai_connectors` is on;
  what a server does when it starts, it does for a side question too. Their tools are
  refused like the others. Before #1096 a side question started none. Its first request waits
  for them as a turn's does (`CLAUDE_CODE_MCP_STARTUP_WAIT_MS`, §9.1): a single-shot process
  waits about 2 s by default, and a server still connecting then would add the removal and
  re-adding of its tools to the request, which a turn's wouldn't have.
- **Its request is the turn's** (#1096). The prompt cache reads a prefix only when the tools,
  the system prompt and the messages are the same, so the side question keeps the session's tools
  and MCP servers, and passes every flag of a turn that shapes the request (`_request_flags`), the
  turn's commit attribution and its memory directory, whose `MEMORY.md` is in the system prompt. A deny rule or `--disallowedTools` would take the tool out of the
  request, and the old `--tools "" --strict-mcp-config` emptied it: the side question then wrote
  the whole context to the cache again, 23k tokens on a 34k session where this argv writes about
  500. The `--append-system-prompt` matters only after a compaction, which renders the system
  prompt again. The permission mode is not part of the prefix; in `auto` and `plan` a turn's
  request also carries its rules for the server-side classifier, which the side question's
  doesn't.
- **The frame goes in the prompt.** On resume the CLI sends the conversation's recorded system
  prompt (`--system-prompt-snapshot`), and an `--append-system-prompt` never reaches the model.
- **The process** waits for a running `auth status` of its account and counts as a turn starting
  until the model answers (§9.4, #307). A timeout or a bridge shutdown stops it the §9.6 way.
- **The answer** is the last non-empty `result`: resuming a session whose turn runs a background
  command adds a `result` for that command's notification. A failed `result` is one plain line:
  the sign-in hint for `AUTH`, the retry advice for a lost refresh race, otherwise the words of
  §7.9 with the error's first line, redacted. The kind is what a turn's failed `result` would have
  (`claude_stream.result_error`), from its text, or the API-error message's
  where it has none, and that message's `error` code (#1565), and from stderr too, as §9.4 says. The
  code and the text are those that held when the last `result` came, unless an API error came after
  it: the model's answer after a failed `result` doesn't end that result's error. So a spend limit
  is a usage limit here too, and a failure with a sign-in code (§9.9) asks for `!login` whatever its
  text, unless the model answered after that error and before the last `result`. Unlike at a turn, a
  missing model's status doesn't hide a sign-in failure.

## 10. Workspaces and git

`workspace/` implements the `WorkspaceManager` protocol (`core/types.py`), and the core calls it for everything in this section. Each `Workspace` has two paths:

- `root`: the repository root, or the worktree root. It is the boundary for every path check (§11.3, §11.4).
- `cwd`: where the agent runs, which is `root` plus `subdir`.

### 10.1 Workspace modes

`WorkspaceManager.prepare(project, mode, slug, subdir)` returns a `PreparedWorkspace` (`repo_root`, `cwd`, `branch`, `base`). Here `project` is `backend.workspace(project_path, project_path)`. It also ensures the `.zab/` exclusion (§10.2).

- **`shared`.** The workspace is the project path, plus `subdir` if one is set.
- **`worktree`.**
  - Command: `git worktree add -b zab/<slug>-<6 hex> <project>/.zab/worktrees/<slug>-<6 hex> HEAD`.
  - `<slug>` is the topic name in lower case, reduced to `[a-z0-9-]` and at most 40 characters.
  - The session's workspace is that worktree, plus `subdir` if one is set.
  - Worktrees are never deleted automatically in Phase 1. `!detach` leaves them in place, and the card shows the cleanup command.
  - A fork (§7.11) branches its worktree from `base_commit`, the commit `fork_base` built from the parent's files, instead of `HEAD` (`PreparedWorkspace.base` reads `fork@<short sha>`).
- If another session in the same shared workspace is `running`, the bridge warns in the new session's first status message. It still proceeds.

### 10.2 The `.zab/` directory

Each project and worktree has a `.zab/` directory holding `inbox/` and `worktrees/`. The bridge makes sure `.zab/` is listed in `.git/info/exclude`, which keeps it out of `git status` without changing any committed file.

### 10.3 Inbox

- An attachment on an owner message is downloaded to `<workspace>/.zab/inbox/<message id>-<sanitized name>`.
  - It uses the temporary URL from `GET /user_uploads/{realm_id_str}/{filename}`.
  - The size limit is `max_upload_mb`.
  - Name sanitizing keeps only `[A-Za-z0-9._-]`, at most 100 characters.
- The core downloads the bytes (it holds the Zulip client). It then calls `WorkspaceManager.save_attachment(ws, message_id, filename, data, mime_type)`, which sanitizes the name, writes the file under `<root>/.zab/inbox/` and returns an `Attachment`.
- The files are passed to the backend as `Attachment`s (§7.3). Codex additionally receives images as `localImage` items.

### 10.4 GitContext

`workspace/git.py` computes the following, cached for each turn:

| Field | How |
|---|---|
| `repo_root` | `git rev-parse --show-toplevel` |
| `head_sha` | `git rev-parse HEAD` |
| `branch` | `git symbolic-ref --short -q HEAD` |
| `upstream` | `git rev-parse --abbrev-ref @{u}` (may be missing) |
| `pushed` | true if `git merge-base --is-ancestor HEAD @{u}` succeeds |
| `web_url` | from `git remote get-url origin`, for GitHub only |

`web_url` accepts `https://github.com/o/r(.git)`, `git@github.com:o/r(.git)` and SSH host aliases of the form `github.com-<alias>` (the deploy-key setup in §13.1 creates these), and normalizes them to `https://github.com/o/r`. Other hosts yield `None` in Phase 1.

### 10.5 Diffs

- **Snapshot.** At session start and at each turn start, `WorkspaceManager.snapshot(ws)` returns a `Snapshot`, which the core stores JSON-encoded:
  - `ref`: the output of `git stash create` (a commit capturing uncommitted tracked changes, made without touching the working tree or the index), or `HEAD` if that prints nothing;
  - `untracked`: the output of `git ls-files --others --exclude-standard`.
- **Turn diff.** `WorkspaceManager.diff(ws, snapshot)` returns a `DiffResult`:
  - the counts, the per-file list (`--name-status` and `--numstat`) and the patch, from `git diff <ref>` (working tree against the snapshot);
  - `new_untracked`: untracked files that are not in the snapshot.

  If the workspace is not a git repository it returns `None`, and no diff message is posted. The core never reads the backend's `native_diff` (Codex's `turn/diff/updated`), which the denylist doesn't filter, and keeps none of it (§6.3; #1439). An empty diff means no diff message is posted.
- **`!diff`.** The same computation against the session's `start_snapshot`.
- **Rendering.** `Renderer.render_diff` (§11.8).

### 10.6 Rules for git calls

- Always pass argument lists, never a shell string.
- Always pass `-c core.quotepath=off` and put `--` before paths.
- Use a 10 s timeout, and set `GIT_TERMINAL_PROMPT=0` and `GIT_OPTIONAL_LOCKS=0`.
- The bridge never fetches, pulls, pushes or commits. Handovers commit through the agent (Appendix A.2).
- The repository is the agent's, so nothing it configures may run as the bridge (a sandbox escape where the agent is sandboxed): every call passes `-c core.fsmonitor=false`, `-c core.hooksPath=/dev/null`, `--attr-source=<the empty tree>` (git 2.41 or newer, the bridge's minimum; the empty tree's id follows the repository's object format, SHA-1 or SHA-256; no `.gitattributes` of the checkout can name a filter or diff driver) and `-c diff.ignoreSubmodules=dirty` (never descend into a submodule's repository); diffs add `--no-textconv`; inherited `GIT_*` variables are dropped except the author and committer identity.
- A workspace is pinned to its repository (`--git-dir` and `--work-tree` recorded when it is prepared or first used) and the pins are persisted in `<state_dir>/workspace-pins.json`, so that neither a nested `.git` nor a replaced worktree `.git` file, before or after a bridge restart, redirects the bridge. What remains: `$GIT_DIR/info/attributes` is read regardless of `--attr-source`.

### 10.7 Turn snapshots for the file server

Behind a per-machine switch (`[render] refserve_url`, the central file server's base URL; empty =
off), the final answer and its diff can link files to the turn's snapshot (issue #36). The
snapshot is **lazy**: `RenderContext.snapshot` is a provider that a message calls only when it
would link at least one file (a resolved reference in the answer, or a name in the diff's file
lists), with the canonical paths it would link. A turn that links no file creates no snapshot
and pushes nothing; the Zulip conversation is its record. The core memoizes the provider per
turn, so the answer and its diff share one snapshot and one push.

On first use the core calls `WorkspaceManager.publish_snapshot(ws, "<session id>/<turn row>",
github_owner=[render] refserve_owner, linked=…)`, `linked` the canonical paths (absolute,
symlinks resolved, as §11.3 resolves them) that the answer and its diff link (#1596): the
answer's references that resolve, uploaded ones included, and every file the diff message lists
but hidden and deleted ones, those its list's "(n more)" leaves out included. The answer asks
first, so the core seeds the provider with the diff's files, and the one commit holds both. The
snapshot starts from a selection of the repository as it stands: tracked changes plus untracked
files (respecting `.gitignore`), minus every denylisted path (§11.4), even a tracked one, minus
changed or untracked files with more than one hard link, and minus untracked files over a
per-file cap (20 MB) and a total budget (50 MB over the whole selection, what the push can carry
within its timeout). Of that selection it holds only what is linked: a linked file; every file
under a linked directory; and for a linked `.html`, `.htm`, `.md` or `.markdown` file (any case),
a regular file rather than a symlink or a submodule, outside the repository's root, every file of
its folder and below, so that a page opens with its images, scripts and data. A page at the root
comes alone. The root itself, a path outside it and a path the selection leaves out bring
nothing; nothing linked means no commit and no push. A turn that links a path whose name holds
U+FFFD gets no snapshot either, since git's names reach the bridge decoded with replacement
characters and such a name may not be the file it reads as: its answer and diff then link as
without the file server. Nor does any turn of a workspace whose root is not its repository's top
level, a shared project configured at `<repo>/project` (the diff's paths are relative to the top
level), whose answers then never link to the file server; every workspace zab prepares for a
workshop, a topic's worktree or the checkout `~/work/<repo>`, is at its top level. It is
built with a temporary index (`GIT_INDEX_FILE`) that starts from HEAD's tree, `write-tree` and
`commit-tree` **without a parent** (a push must not carry the checkout's unpublished history,
whose commits may hold denylisted files), with a `Nonce: <64 hex>` line in its message, 256 bits
from `secrets` as a share's and kept nowhere else, so that no one who has the files can compute
the commit, and kept under `refs/zab/turns/<session id>/<turn row>`, created only if absent. It
is then pushed to `origin` as that same ref
(`git push origin <the commit's first 12 digits>:refs/zab/turns/<s>/<t>`, so the commit just
made, whatever the ref here names by then, and not whole on this push's command line; only
another ref named by those very digits, a branch say, made in the checkout in that moment, would
be pushed in its place, #1606; with the deploy key alias that `zab
setup-repo` configured, §10.6 hardening, a 120 s timeout, its wall time logged at INFO), only when `origin` is a GitHub
repository of `[render] refserve_owner`, the account or organization whose repositories the
server serves, its `ZAB_FILES_ORG` (`workshop/files/README.md` §3). `push_config.py` writes it
from the workshop's `github_org` (`--refserve-owner`, #693). Its default, `MathAgents`, the
example deployment's organization, is for configs written before that. The branch, the index and the working tree are
never touched, and no branch is pushed. Once per name: a retried completion whose
ref is in the checkout only reads it on GitHub. While GitHub has the ref at the same commit, that
commit is reused, whatever the retry links, and nothing is pushed. When GitHub no longer has the
ref, has another commit there or can't be read, there is no snapshot, and the ref here stays: the
ref was revoked, perhaps from another VM (below), or its push never landed, and the two can't be
told apart. So an answer whose push failed, and whose posting is retried, gets no links to the
file server on the retry either (#1606). An answer already rendered, whose posting is retried
only once its links have ended (below, 30 days), keeps those links (§6.3): the retry neither says
so nor makes a new snapshot, and the page they open says how to get a link again (#1599). The
commit's date is always the VM's clock, never one
inherited from the bridge's environment (#1599).

The core turns the result into `PublishedSnapshot(sha, url)` with
`url = {refserve_url}/{repo}/{sha}`, where `repo` is the name of `origin`'s repository (the
server's configuration fixes the owner). The links of §11.3 and the diff's new-file list then
point there, ahead of GitHub permalinks: anyone with a link can open the server's copy, while a
GitHub link needs the reader's account to have been invited to the repository (issue #36). The
server (`workshop/files/`) fetches `refs/zab/turns/*` from GitHub with a
read-only token and serves only full shas that are tips of those refs, so the denylist-filtered
snapshots are the only content it exposes; anyone with a link can read that file. It removes
its copy of a repository that was deleted or transferred within about an hour, telling that
apart from a failure, an outage or a bad token (`workshop/files/README.md`, *Operations and
bounds*; #714); a browser that has opened a file keeps it. Its code is updated from Zulip,
`!upgrade-files` on the admin server, which its own helper pulls and checks against its own
`allowed_signers` (ADMIN §1.6, #993). A link's form is
permanent once posted, so the URL scheme does not change; what it opens is not. An answer's
snapshot is served for 30 days after its commit's date (the files host's
`ZAB_FILES_SNAPSHOT_DAYS`, #1595), its responses cached no longer; from then on every URL of it
answers 410 with one page, which holds nothing of the snapshot: the link has ended, its files may
still be in the participant's repository, and to get a link again, ask the agent to link the file
again, or for a share link. A snapshot whose commit is over 256 KiB, or a tag at a turn ref, is
never served, and a request for it reads no more of it than its header (#1599), though a fetch
of its repository reads it whole; the bridge's snapshot commits carry a line or three. What one
repository's fetch or folder listing costs the host isn't bounded further, by decision (Dec 23,
#1599; `workshop/files/README.md`, *Operations and bounds*). Share
links and live links (below) are served until they are
revoked, or a share link made for a time until then. When there is no GitHub origin of
that owner, when the push fails, or on any other failure, the provider returns None and
rendering is exactly as without the file server.

**While the file server is behind** (#2022). A link whose commit it hasn't fetched yet answers 503,
with `Retry-After` and one sentence that says so, until the server has asked GitHub: while its
fetch of the repository goes on, which may take minutes, and when it failed or was put off. A 404
says that GitHub doesn't have the commit at a ref served here, or not the repository, or that the
server couldn't read its own copy.

**Revoking an answer's link** (#1596). When the participant asks, the agent runs `zab share
--revoke <the link>` in the topic's checkout. It reads the repository's `refs/zab/turns/*` on
GitHub, deletes every one at the link's commit in one atomic push, each only while GitHub still
has it at that commit (a lease: a ref replaced since is another snapshot's, and stays), and the
same refs here. A completion retried later in this checkout then makes a new commit, with a new
link, rather than push the revoked one again; one retried in another VM's checkout, which still
has its ref, publishes nothing (above). But a push of every ref from that other checkout
(`git push --mirror`, or `refs/*:refs/*`), which zab never makes, puts the revoked snapshot back
on GitHub, and its link opens again after the file server's next fetch, for what is left of its
30 days: the answer must then be revoked again (#1606). When the push fails or its
answer is lost, it reads the refs again: with none left at the commit, they are deleted, and it goes on; when GitHub can't be
read either, it says that the links may not be revoked, and to run the command again (#1606). It
then asks the file server for a commit no one has, which makes the server fetch the repository
and prune the refs deleted (a known tip never fetches), and says what it deleted. It asks once
under the repository's name, and, for a link that has another name on the file server, once under
that one too: a link made before a rename is served from a mirror of its own. When a revocation
finds no turn ref at the link's commit, the link may have been revoked before and the fetch asked
for then have failed: for a link on the file server under this repository's name, it asks once
more, under that name alone, says whether the server took the request, and exits 2; so does
`--revoke-answers` that finds none. Any other link is refused with no request (#1606). It asks for
nothing else, and says nothing of what the server serves then, which a 404 can't tell. `zab share --revoke-answers` does so for every turn
ref of the repository, whichever VM pushed it. Share links and live links are unchanged. The
file server needs no change for it: it serves a turn's commit only while it is a tip of the refs
it fetched. Its next fetch can be held off (a minute after a failed fetch, or as long as that one
took) or a long one be under way (15 minutes at most), which it answers with a 503, and the link
opens until then (#2022). A browser keeps what it opened; another answer's link to the same file is another
link, and keeps working. The agent's argument is matched against fixed patterns, and only its
40-hex commit and, for a link on the file server, its repository's name are used: the request
goes to `[render] refserve_url` alone, and the refs deleted are this repository's. After the VM
has ended, a deployer revokes an answer's link on the file server: `server.py unshare-answer <repo>
'<link>'`, the whole link or the 40 hex digits that follow `/<repo>/` in it, or `server.py
unshare-answers <repo>` for every answer the file server has fetched
(`workshop/files/README.md`, *Share links*); for an answer that a long fetch is still bringing, once
that fetch has ended (#2022). Each commit is recorded in the share store's
`zab-revoked`, which every request reads first, and nothing is deleted, there or on GitHub.
Otherwise the link ends 30 days after its answer, or once the file server has removed its copy
of the deleted repository (`workshop/files/README.md`, *Deleted and transferred repositories*).
Where a repository's `zab-revoked`, which holds its revoked share and live links too, is there and
can't be read, the server stops serving that repository until it can: each of its links answers
503, "try again later" (decided Dec 23, #1606; built in #1686: a server without that change takes
the record for an empty one, so that revoked links can open again).

**Share links** (#710). An answer's link opens every file that answer and its diff link, for 30
days (one posted before #1596, its whole snapshot), so sharing one file through it shares those
too. `zab share PATH…`, which an agent runs when the participant
asks for a link to give others, makes a commit of only those files and folders, as they stand in
the working tree, with no parent and a random 256-bit nonce in its message (so that no one who
knows the files can compute the link), under `refs/zab/shares/<name>`, and pushes it as a turn
snapshot is pushed. A folder holds what a snapshot would of it; a path named that a snapshot
would leave out (the §11.4 denylist, the caps, a symbolic link, a submodule, anything outside the
repository) is refused, and nothing is pushed. Its link is the snapshot's form,
`{refserve_url}/{repo}/{sha}/` and the path for one file or folder. `zab share` opens the link
once, and withdraws the share if the server doesn't serve it, saying, at a 503, that the server
is still fetching the repository, or can't just now (#2022); `zab share --live` first puts the
live link's refs back where they were, since the server may have moved the link at an opening
whose answer never came, and asks the server to follow them (issue #1219). It moves and puts
back each ref only from the value it read, so a concurrent run's update is never overwritten,
and it keeps a share that a concurrent run may put the link back to. The server keeps its
own copy of each share, apart from its mirrors, so that a share outlives its VM and its
repository, until its ref is deleted from the repository it came from (`zab share --revoke`,
which asks the server to check it at once, or a deployer: `workshop/files/README.md`, *Share
links*).

**For a time** (#1595). When the participant asks for a time limit, the agent runs `zab share
--days N PATH…` (1 to 3650): the commit's message carries `Days: N` beside its nonce, and the
server ends the share N days after the commit's date, as it ends an answer's snapshot, with a
410 page in a share's words; until then its responses are cached no longer. A limit the server
can't read ends the share at once, as does a share commit over 256 KiB, which `zab share`
never makes (it refuses paths whose names take its message over 128 KiB), and whose message the server doesn't read. `zab share` gives the link only when the share's first
opening carries that end as its `Expires`: a server before #1595 sends none, and would serve the
share until it is revoked, so the share is withdrawn instead. The VM reads that end before it
pushes anything, so a failure to read it shares nothing (#1600). `zab share --list` shows, beside
the date of a share made on the VM, the days it was made for (`made for N days`), never its
end, which is the server's to keep: the VM can't confirm it after the first opening (#1600). For
a share made on another VM, whose commit the checkout doesn't have, it says that a limit, if
any, isn't known there. Beside a commit made by hand whose date git can't read, it says
`(no usable date)` (#1600). A live link (below) takes no limit: `--live` with `--days` is
refused. Only a live ref pushed by hand can lead to a share made for a time, which ends at its
time all the same.

**Live links** (#1109). For a page whose content changes, such as a project dashboard,
`zab share --live NAME PATH…` makes a share as above, named `live.<NAME>.<time>`, and points
`refs/zab/live/<NAME>/<token>` of the repository at it. Its link, `{refserve_url}/{repo}/live/
<token>/` and the path, never changes: the token, 128 random bits, is made at the name's first
run and read from GitHub at each later one, so it survives a VM's restart and a spare's
hand-over and is never in a file that could be committed; another name gets another token. The
URL keeps the path of the name's first version, so a later run that doesn't share it again is
refused. The
file server answers the link with a 302, marked `Cache-Control: no-store`, to the same path in
the share that the token names now; the shares keep their immutable caching. It keeps its own
copy of each link with its shares, so a live link outlives its VM and its repository too.
`zab share --live` pushes the live ref before the share's first opening, and the server moves
the link at that opening, under the fetch that takes the new share (issue #1112): only the owner
knows a new share's commit, so no request a link holder can make moves a link to a share the
server doesn't hold yet, or spends any budget that a move needs, and a move shows within
seconds; an opening may wait, 35 seconds at most, for a finish (below) that holds the
repository's gate (Codex round 6 on #1282), and a finish that makes a discarded mirror again
spends one of the new mirrors' fetches, 60 a minute, which an opening that makes one needs too
(Codex round 7 on #1282). The server's hourly check takes any other. Its
recheck, `POST /_zab/recheck/<repo>/live/<token>`, which the run asks after, lists the
repository's refs on GitHub, without an API call while the link's ref is there
and names the share the server's link names. When the ref names another share that the server
already holds, anyone's recheck moves the link there, after the ref as the owner set it now: a
move cut short, a first run's too, whose token the server records before it takes the share
(#1287), or a ref put back after a failed opening. It does so under the gate of a fresh
fetch, so never back past a newer share, at the cost of that fetch and one API call (issue
#1219). A token unknown or revoked gets the server's plain 404.
`zab share --revoke NAME` deletes the live ref and every `live.<NAME>.…` share, then asks that
recheck, which finds the ref gone and checks every share of the repository, so the link and the
versions it led to stop within about 10 seconds: the token's recheck answers once every 10
seconds, and the first after the deletion, anyone's, revokes. When the deletion's push
fails or its answer is lost, the run reads the refs again, as for an answer, and goes on only when
what it listed is at no such ref, whatever the ref's name: a share's commit, a live link's token
(#1606). A share's recheck,
`POST /_zab/recheck/<repo>/<sha>` (#710), lists the refs first too, and answers `kept` while the
share's ref is there, at no other cost. A revocation, a recheck that finds a ref gone, spends a
budget of its own, 30 an hour for each repository and 120 for all of them, which no one holding
a link can spend while its refs are there (#1219). That holds while the hour's listings last,
3,600 for all repositories and 900 for one (#1287). Once they are spent, the live recheck
answers 503, and a share's
recheck checks with the repository's ID on the share rechecks' budget, also 30 an hour for each
repository and 120 for all; once that is spent too, the revocation waits for the hourly check
(issues #1227, #1219).
Until then, a version that a move leaves keeps its own link (`workshop/files/README.md`, *Live
links*).

## 11. Rendering agent text

`render/` implements the `Renderer` protocol in `core/types.py`:

- `render_agent_text(text, ctx)` turns a final answer into Zulip message parts that are ready to post.
- `render_inline(text)` handles one line of **prose**: commentary, or a reasoning heading. It applies steps 1, 3 and 5 below, with no links, uploads or splitting. The core wraps command lines and paths in code spans itself and never passes them through `render_inline`, so `$VAR` in a shell command is never treated as math.
- `render_diff(diff, ctx)` builds the diff message (§11.8).

The steps of `render_agent_text`, in order:

1. Redact secrets (§11.6).
2. Protect code: replace fenced blocks (```` ``` ```` and `~~~`, including longer fences) and inline code spans with placeholders.
3. Convert math (§11.2).
4. Rewrite links and collect uploads (§11.3, §11.4). This step looks inside the protected inline code spans, but not inside fenced blocks.
5. Neutralize mentions (§11.5).
6. Restore the code.
7. Split into parts (§11.7).

Every step is a pure function except step 4, which is async because it uses the Workspace and the upload callback. Each needs table-driven unit tests.

### 11.1 Zulip markdown notes

Zulip renders CommonMark-like markdown with GFM tables, fenced code with a language tag, spoilers (```` ```spoiler Title ````) and math. In the reply, headings deeper than `###` are downgraded to bold text. A time written `<time:2026-10-27T01:08:38Z>` shows in each reader's own time zone; the agents' instructions ask for it, in UTC (issue #673). The bridge takes `<time:` up to the next `>` on the same line, at most 100 characters after `<time:`, as one such time.

### 11.2 Math

Zulip writes inline math as `$$…$$` and display math as a ```` ```math ```` fenced block. Conversions, applied outside code:

| Input | Output |
|---|---|
| A paragraph consisting only of `$$ … $$`, whether on one line or several | ```` ```math ```` block |
| `\[ … \]` | ```` ```math ```` block |
| `\begin{align*}`, `align`, `equation`, `gather` or `multline` environments outside any delimiters | ```` ```math ```` block, with the environment kept |
| Inline `\( … \)` | `$$…$$` |
| Inline `$…$` | `$$…$$`, following pandoc's `tex_math_dollars` rules: the opening `$` is followed immediately by a non-space character, the closing `$` is preceded immediately by a non-space character and not followed by a digit, and the math contains no blank line |
| Existing inline `$$…$$` | Left alone |

The test table must include:

- `$100 and $200` stays unchanged;
- `costs $5.` stays unchanged;
- `$x$-adic` becomes `$$x$$-adic`;
- `\mathbb{Q}` and `\overline{\mathbb{Q}}` survive byte for byte;
- dollars inside code are never touched.

### 11.3 Links

**Candidates:**

- markdown links `[label](target)` whose target is not a URL, anchor, `mailto:` or `/user_uploads/…`;
- inline code spans that look like a path, optionally with a line suffix;
- bare tokens of the form `path:line` or `path:line-line` whose path contains `/` or has an extension.

Nothing inside such a Zulip time (§11.1) is a bare or link candidate.

Codex tends to write markdown links with absolute paths; Claude tends to write `` `src/foo.py:120` ``. Both must work.

**Resolution:**

1. Strip a `:L`, `:L-M` or `#Lx-Ly` line suffix.
2. Resolve a relative path against `Workspace.cwd` first, then against `Workspace.root`; accept an absolute path as is. The bridge context (Appendix A.1) asks for repository-relative paths, but agents also write cwd-relative ones.
3. Canonicalize with `Workspace.realpath` (resolving symlinks), and reject anything outside `Workspace.root`.
4. Check that it exists.
5. In a turn's final answer, prefer the files the turn touched (`RenderContext.turn_files`: the files it created or modified, from its diff against the start snapshot, §10.5). This applies when a relative path resolves to a file the turn did not touch, or to nothing. Then the one touched file whose repository-relative path is the written path, or ends with `/` and the written path, wins. An answer that lists files it just created writes them relative to where it created them, and the root may hold a tracked file with the same name (issue #36, a bare `README.md:1`).
   - If several touched files match a path that would resolve to an untouched file, the reference is ambiguous: show it as code, linked nowhere.
   - Without turn information (commentary, outside a turn), steps 1 to 4 decide alone.

Batch the git queries for all candidates in a message: tracked (`git ls-files -z -- <paths>`), modified (`git diff --name-only HEAD -- <paths>`), and directories.

The rows are checked in order, and the first match wins:

| Case | Rendering |
|---|---|
| Does not exist | Leave the text unchanged |
| Extension in `auto_upload_ext` (images, PDF), accepted by `check_upload` | Upload it (§11.4) and link the upload, even if it is committed; image uploads preview inline |
| In the turn's snapshot (§10.7: the file server is on, and the snapshot, which holds what the answer and its diff link, was pushed) | `[label]({snapshot url}/<path>)`, directories with a trailing `/`; for every other file type, committed and unchanged ones included. A source file the server renders with line numbers (`zab.render.links.SERVED_LINE_EXT`, the server's languages but Markdown) keeps the line as `#L<first>`, the only line anchor its pages have, so a range opens at its first line; other files get no anchor. The label keeps the line as written (issue #448) |
| Tracked, unmodified, `pushed`, `web_url` known (no snapshot) | `[label](https://github.com/o/r/blob/<head_sha>/<path>#L10-L20)`; directories use `tree/` |
| In a turn's final answer: extension in `[render].auto_upload_text_ext` (`lean`, `tex`, `py`, `md`, `json`, `csv`, …; not HTML), valid UTF-8 without NUL bytes, at most `max_text_upload_kb`, accepted by `check_upload`, and fewer than `max_text_uploads` distinct text files uploaded for this answer so far | Upload a copy, with secrets redacted as in the answer (§11.6), as `<name>.<ext>.txt` (a `.txt` file keeps its name; Zulip shows `text/plain` in the browser but offers `.lean` or `.md` as downloads) and link the upload, labelled with the path. A snapshot at posting time, like images (issue #36) |
| Anything else that exists | Code span `` `path:line` `` followed by ` *(local)*` |

Permalinks use the SHA, never a branch name, so links stay correct as the branch moves.

### 11.4 Uploads

- `RenderContext.upload(Upload)` is supplied by the core. It calls `POST /user_uploads` and returns the URL. It also deduplicates per session by (path, sha256), with a cache in `kv`, so the renderer does not need the store.
- Every candidate first goes through `WorkspaceManager.check_upload(ws, path, explicit=…)`, which applies the root check, the denylist and the size limit and returns an `Upload`, or raises `UploadRefused(reason)`. `explicit=True` is for `!file`, which allows any extension.
- **Automatic uploads** cover files with extensions in `render.auto_upload_ext`. The size limit is the smaller of `max_upload_mb` and the server limit.
- **`!file PATH`** uploads any file type under the same limit.
- The **denylist** is checked for both, after resolving symlinks. The path must be inside the workspace root. Refuse:
  - anything under `.git/` or `.zab/worktrees/`;
  - the names or patterns `.env*`, `*.pem`, `*.key`, `id_*`, `*.zuliprc`, `zuliprc`, `.netrc`, `auth.json`, `.credentials.json`, `.git-credentials`, `.pypirc`, `.npmrc`, `*.p12`, `*.pfx`;
  - anything under `.ssh/`, `.codex/`, `.claude/`, `.config/zab/` or `.aws/`.

  Directories match anywhere in the path and names match the file's own name, both without regard to case (`zab.workspace.denylist`).
- The same denylist applies to **share links** (§10.7, #710): `zab share` refuses a denylisted
  path, leaves denylisted files out of a folder, and the file server applies it again.
- The same denylist applies to **turn diffs** (§10.5, §11.8): a changed file it refuses is excluded from the patch and the counts, and listed in the stat as `<path> | changed (contents hidden)`; a name whose exclusion cannot be expressed hides the whole patch.

### 11.5 Mentions

- Wildcard mentions (`@**all**`, `@**everyone**`, `@**channel**`, `@**stream**`, `@**topic**`) and group mentions (`@*group*`) become inline code.
- Every other `@**Name**` becomes a silent mention, `@_**Name**`.
- The bridge's own notification mentions are added by the core after rendering, so they are not affected.

### 11.6 Secret redaction

Replace matches with `[redacted <kind>]`:

| Kind | Pattern |
|---|---|
| OpenAI key | `sk-(proj-)?[A-Za-z0-9_-]{20,}` |
| Anthropic key | `sk-ant-[A-Za-z0-9_-]{20,}` |
| GitHub token | `gh[pousr]_[A-Za-z0-9]{36,}` and `github_pat_[A-Za-z0-9_]{50,}` |
| AWS access key | `(AKIA\|ASIA)[0-9A-Z]{16}` (long-term and temporary keys) |
| JWT | `eyJ…` `.` `eyJ…` `.` `…`: three base64url segments, the first two starting with `eyJ`, as a whole token |
| Private key | `-----BEGIN [A-Z ]*PRIVATE KEY-----` through the matching `END` line |
| PGP private key | `-----BEGIN PGP PRIVATE KEY BLOCK-----` through the `END` line |
| Zulip API key | a line `key = [A-Za-z0-9]{32}` (blanks around `=` optional, one leading diff or list prefix character kept; a line ends wherever `str.splitlines` ends one, a lone `\r` included), the value of `ZULIP_API_KEY=…` (quoted or not), and the key in `curl -u user:key` / `--user user:key` |
| HTTP credential | what follows `Bearer`, or `Basic` after `Authorization` with no letter or digit between them (but a byte string's `b`), the words in any case: 20 characters or more, one of them a capital letter or a digit, whole. The placeholder is `[redacted token]` |

A key prefix (`sk-`, `sk-ant-`, `gh…_`, `AKIA`/`ASIA`) matches only at the start of a token, never inside a longer hyphenated or alphanumeric one: a URL slug such as `…-the-unit-disk-to-…` or `…/task-scheduling-…` is not a key. A match runs to the end of its token (`[A-Za-z0-9_-]`): what follows a key in the same token is redacted with it, so `AKIA…ghp_…` is one placeholder. The exception is a glued `ZULIP_API_KEY=`, `-u ` or `--user `: the Zulip rules for those have no token guard and run first, so their key is redacted wherever it stands. A JWT glued behind a key, whose header is then the end of that token, goes with the key. Its payload and signature, with a header that is nearly always one of a few, are the bearer token. Every segment dot-joined after them goes too, empty ones included, because where a further JWT would start in that run isn't known (#821). The limits: a JWT glued behind a word that is no key starts no token and is shown, like any key inside a word. One glued behind another JWT shows its payload and signature, because the first JWT's last segment takes its header. One pass leaves nothing that a second pass would redact (#666). Redaction is a safety net, not a guarantee. It also applies to status-message titles.

Cost: a text that ends a line where a regular expression's `^` and `$` don't see one (a `\r` that no `\n` follows, or another `str.splitlines` line end) gets a second pass for the Zulip key line, about 25% more time, file uploads included. A text whose line ends are `\n` or CRLF doesn't (#666).

A `?token=` in an address has no pattern of its own, since it is how a person opens what they asked for, such as a notebook server (#1565). The table's patterns hold for its value all the same: a JWT there is redacted.

### 11.7 Splitting

- If the text fits in `max_message_length − 200`, post one part.
- Otherwise split at blank lines outside code fences. If a fence must be split, close it at the end of the part and reopen it with the same info string. Parts are labeled `(1/3)` and so on.
- If there would be more than 3 parts, upload the full rendered text as `answer-turn<N>.md` and post the first part plus a link.

### 11.8 Diffs and spoilers

- The diff is always its own message, posted after the final answer (§4.9), and before the `!login` line of a turn that lost its sign-in (§4.6).
- **One visible line**, then **one collapsed spoiler** (issue #36, from a rehearsal): most readers read only the line, and a long turn must not post a long message after every answer.

  `````
  Changes: 7 files (+1210 -3), 5 new
  ````spoiler Details
  - [`genus2/curves.py`](https://files.<domain>/<repo>/<sha>/genus2/curves.py) new, +800 -0
  - `old/notes.txt` deleted, +0 -3
  - `plots/fig1.png` new, binary
  - `.env` changed (contents hidden)
  - `README.md` +2 -1
  ```diff
  …
  ```
  ````
  `````

- The line counts every file the turn touched, committed or not, with the total insertions and deletions and the number of new files. When the patch is uploaded it ends with `: [turn<N>.diff](…)`; when it cannot be, with "(diff too large to inline)" or "(diff too large to upload: …)". The core's "Changes may also include work from…" note (several bots in one folder) follows the message, outside the spoiler.
- **The file list** replaces the `--stat` block and the old "New files" list. It comes from `DiffResult.files` (`DiffFile`: path, status, counts, binary, hidden), which the workspace fills from `git diff --name-status`/`--numstat` against the start ref, then the new untracked files as `new`, counted by reading them (regular files only, size-capped).
  - Each line is the path, linked to its copy in the turn's snapshot when there is one (§10.7; hidden and deleted files never), then `new`/`deleted` where it applies, then `+a -d` (`binary` instead for binary files; nothing when the count is unknown).
  - Hidden (denylisted, §11.4) files read `changed (contents hidden)` (`new, contents hidden` for an untracked one), without counts or link.
  - The list is clipped with "… (n more)" to fit.
- **The patch** follows the list inside the spoiler only if it is at most `diff_inline_max_lines` lines **and** the whole message, fences included, fits in `max_message_length − 200`. Otherwise it is uploaded as `turn<N>.diff` (linked from the visible line) and the spoiler holds only the list.
- Every fence is longer than any backtick run it contains (the patch, the file names' code spans), so nothing inside can close it. Everything inline is redacted (§11.6) and has its mentions disarmed (§11.5). An empty diff posts nothing. `!diff` uses the same message.

## 12. Security model

### 12.1 Threats and mitigations

| Threat | Mitigation |
|---|---|
| Another org member drives someone's agent | Allowlist = the bot's owner (§4.5 rule 1); sessions only in private channels (§4.3) |
| Another bot drives an agent, or two bridges answer each other | Bot senders are always ignored; shared-topic rule (§4.5) |
| Agent output pings everyone, or leaks secrets | Mention neutralizing (§11.5); redaction (§11.6); upload denylist (§11.4) |
| Path traversal through agent-supplied paths | Canonicalize and check the root; symlinks resolved before the check (§11.3, §11.4) |
| Shell injection | Argument lists only; no Zulip-supplied string is ever passed to a shell; no command that runs arbitrary input |
| Unsandboxed app-server APIs | `thread/shellCommand`, `process/spawn` and `command/exec` are never used (§8.9) |
| Credentials | The bridge never reads agent credential files. API-key variables are scrubbed for Claude (§9.1) and must be absent from the Codex daemon's environment (§8.9). |
| A background job's end reaches the wrong topic, or its record carries secrets | The bridge attaches a job only to its bot's own session, with a turn running at the job's start (against mistakes: a prompt-injected agent can write the job's files, §12.2); only the job's name and numbers reach Zulip; its saved environment is scrubbed and mode 0600 (§7.14) |

### 12.2 Known residual risk in Phase 1

zab runs as the same Unix user as the agent, so a prompt-injected agent can read the bot's zuliprc. With it, the agent can read every channel the bot is subscribed to. It can also post wherever the bot's **owner** can post, not only where the bot is subscribed:

- Zulip lets a bot send to any channel its owner can send to (`access_stream_for_send_message`: "Bots can send to any stream their owner can"). That includes the owner's private channels.
- Zulip accepts `widget_content`, such as buttons, from any sender.
- Both were verified live on Zulip Cloud: a participant's bot that was not subscribed to a private channel posted there, because its owner was (DECISIONS, the V2 row of the verification log; ADMIN §1.5).

For a person's own bots (D3), the owner is that person, so the key reaches no further than they do. For bots that one account owns for many people, it reaches every channel of that account.

On the admin server's fleets that account is `zab-provisioner`, which owns every participant bot. It is never subscribed to `#zab-admins` or to an organizers channel, but it is subscribed to every workshop's `#<ws>-fleet-alerts` channel and to its participants' channel where it has one (BOOTSTRAP §5.4; the waker posts failed wakes in the alerts channel with the participant's bot). So a prompt-injected agent on any workshop's VM can post in those private channels of every workshop on the server.

Mitigations:

- one bot per backend per machine;
- bots subscribed only to their owner's project channels;
- keys regenerated when a machine is retired;
- on workshop VMs, keys that die with the VM (`workshop/admin/README.md` §7.3);
- on the admin server's fleets, no bot is ever obeyed: the admin bots never obey a bot, and warn about any message from a sender they don't recognize (ADMIN §1.5, §2.1); nothing takes commands in an alerts channel.

This is documented, not solved, in Phase 1.

### 12.3 Cross-user isolation (deferred, §18.1)

On a machine where the agent runs under its own account without sudo, real isolation is possible:

- zab runs as another user and reaches the daemon socket, either with group permissions or with `sudo -u <agent user> codex app-server proxy --sock <path>` (the proxy speaks the websocket upgrade over stdio).
- File and git operations go through the app-server's `fs/*` methods, and git through a fixed argv allowlist.
- The contract's `Backend.workspace()` indirection exists so this can be added without touching the core.

## 13. CLI and packaging

### 13.1 Commands

| Command | Behavior |
|---|---|
| `zab init [--profile P] [--bot NAME --zuliprc FILE --backend B]…` | Writes the config and copies each zuliprc into place with mode 0600. Validates that each bot works (`GET /users/me`) and is a bot, then shows its owner. Prints the next steps. Idempotent: re-running adds or updates entries. |
| `zab doctor [--json]` | Checks: config valid; credential files 0600; each bot authenticates; the owner resolves; each project path is a git repo; each backend's `doctor()` passes (logins, versions, single daemon); `git` present; clock skew under 5 s; root and project filesystems report used percentage and free GiB, with a non-fatal `disk` warning at 85% used; where `zab.service` is installed, `<bot>:sentinel` for each bot (issue #588): `zab-sentinel.service` installed and active, and the bot's mark (§13.5) from this boot, by a live process, as this bot and rewritten within 3 minutes, else a non-fatal warning whose detail starts with its state: `not installed`, `down`, `no mark` or `stale`, in which DM `!restart` is unavailable and the bridge answers DM `!vm` itself, or `unknown` when `systemctl --user` gives no answer (the user's systemd out of reach). Exit code 0 means all good. |
| `zab run` | Foreground bridge. Logs go to stderr and the log file. SIGTERM triggers a graceful shutdown (§9.6). |
| `zab status [--json]` | Reads the store: sessions, their state and topic links, running turns, and (`--json`) `last_activity`, the newest message taken in for the agents or turn start or end, as idle stop counts it (null for none; absent, unknown, when the newest of those times is one no number reads, SQLite sorting TEXT and BLOB above every number: #1351, #1370), and `settings` (#1163): the five rollout settings (`steer`, `multi-party`, `raw-log`, `unmentioned`, `claude-effort`) as `running`, the defaults recorded by `zab run` once every bot has started, with that time, `ready_at` (null before a bridge of 0.2.27 or later has been ready; the running process's while `zab.service` is active, and after a failed start or a stop the last ready bridge's), and as `file`, the config's now, `raw-log` from its `service_env`; and as `chosen`, what the participant chose on the VM over a default: `unmentioned`, the rule their DM `!unmentioned all|last` set for every bot of the VM (§4.5), which is what they get where it is set and `bridge.multi_party` is on, and which a rollout doesn't change. A null value says nothing, neither agreement nor a difference: no record, no Claude backend, two Claude backends whose `steer` or `claude-effort` differ, no effort configured, or no `!unmentioned` sent. `--json` also gives `tokens_last_hour` (#1108), from the token log (§6.2): for `claude` and `codex`, both always, the number of counted `turns` that ended in the last hour and the sums, each turn's whole, of their `input_tokens` (the cache's reads and writes included), `cache_read_tokens`, `cache_write_tokens` and `output_tokens`, null for a count that none of those turns reported, and 0 throughout where no turn was counted; whole numbers or null alone. The field is absent before a bridge that keeps the log has opened the store, or when the log can't be read. `--json` prints strict JSON whatever the store holds (#1351, #1370): it loads with `json.loads`, holds no `NaN` or `Infinity`, and every string in it re-encodes as UTF-8, no lone surrogate (one of I-JSON's rules for strings, RFC 7493 §2.1, which also excludes noncharacters; those are kept). A value edited into the store that would break that reads null, or with U+FFFD for bytes that aren't UTF-8. A lone surrogate in a `kv` string, as JSON's `\ud800` escape or as its UTF-8 bytes in a BLOB, gives no topic link, or a null `running` value, in either form; its UTF-8 bytes in TEXT, which aren't UTF-8, give no topic link either, and read with U+FFFD in a `running` value. Works while `zab run` is running; reads no credential. |
| `zab gate close \| open [--config PATH]` | The admission gate (§7.4.1, issue #996), for a rollout of idle VMs alone. `close` closes it and, once the turns admitted before it are in the store, prints one JSON line: `now`, the running `turns`, `activity` (`last_activity`, absent when that is), the background `jobs` (null when the user manager doesn't answer) and `sign_in`, whether a `!login` sign-in is under way (§7.4.1, #1196). `close` fails unless a running bridge holds the gate's mark (`{"error": "NoGatedBridge"}`: none runs, or one of a release before the gate). `open` removes it. Either runs as the bridge's user, the owner of its state directory, and refuses anyone else. On a failure either prints `{"error": …}` and exits 1: a failed `close` opens the gate again, and a failed `open` leaves it as it was. |
| `zab sentinel [--config PATH]` | The DM `!vm` and `!restart` of issue #204, run by `zab-sentinel.service` (§13.3). |
| `zab service install [--keep-codex] \| uninstall \| status` | Linux only. Writes and enables the systemd user units in §13.3 and runs `loginctl enable-linger $USER`, printing the sudo command if that needs it. `--keep-codex` (#1350; `push_config.py --if-idle`) leaves every Codex daemon's unit as it was where the install would restart or stop a daemon (§13.3). The user manager does not inherit the login shell's `PATH`, so the command bakes `Environment=PATH=…` into both units: configured prepends, then non-standard directories of the `codex`, `claude`, `uv`, `git` and `gp` it finds with `shutil.which`, then `~/.local/bin:/usr/local/bin:/usr/bin:/bin` in that order. Finding a tool in a standard directory does not promote that directory. `zab init` likewise records absolute paths for the backend binaries in the config. `zab doctor --service-env` re-runs the checks with the unit's `PATH`. When run through `sudo -u`, the caller must provide `XDG_RUNTIME_DIR=/run/user/<uid>` (`workshop/admin/README.md` §2, step 4). |
| `zab dev <subcommand>` | Developer tools, not for users: `claude-turn`, `record-claude`, `scrub` and `record-codex`. `cli.py` dispatches `zab dev *` and `zab setup-repo` / `zab preflight` to modules in `zab/dev/` and `zab/tools/`. |
| `zab setup-repo OWNER/REPO [--path DIR] [--yes]` | Deploy-key flow for machines without GitHub credentials (the workshop VMs). Details below. |
| `zab preflight [--json]` | Workshop readiness checks (§13.1). Details below. |
| `zab history (--list-topics [--match TEXT] \| --channel C --topic T) [--limit N] [--before ID] [--bot NAME]` | An agent's read-only view of another topic, as the session's bot (§5.6, §12.2). `C` is a channel's id or name, an id first. |
| `zab share [--days N] PATH… \| --live NAME PATH… \| --list \| --revoke LINK\|NAME` | An agent's share link: some files or folders alone, served by the file server until revoked, or with `--days N` for N days (§10.7, #710, #1595); `--live`, a fixed URL that follows the newest share made under NAME (#1109). |
| `zab job start [--report \| --no-report] --name NAME -- CMD ARG… \| list [--all] \| status NAME \| log NAME [-n N] \| stop NAME` | An agent's background job, which outlives its turn (§7.14). Linux, under a systemd user manager. `zab job _exec` and `_ended` are its unit's own. |
| `zab version` | Prints the version. |
| `waker run \| status \| selfcheck [--config PATH]` | The waker (§13.4): the package's second console script, run by its service on the waker's host. |

`zab setup-repo` steps:

1. Generate `~/.ssh/zab_<repo>` (ed25519, no passphrase).
2. Add a `Host github.com-<repo>` block to `~/.ssh/config`.
3. Print the public key and the URL `https://github.com/OWNER/REPO/settings/keys/new`, with the instruction to tick "Allow write access".
4. Wait for Enter, unless `--yes`.
5. Clone to `--path` (default `~/work/REPO`), or set the remote of an existing checkout. With `--yes`, whose caller may have registered the key a moment before, a clone that GitHub refuses (`Permission denied (publickey)`, `Repository not found`) is tried again 5 s after each refusal, no try beginning more than 30 s after the first; any other failure ends at once, and so does a refusal after the wait of step 4, whose message says to add the key (#1718). git keeps what it made when it is killed, as at the limit (600 s, all tries together), or when only the checkout of the files failed. That is not removed, since it can't be told from what someone else put there; the message says to remove it, if nothing in it is needed. And a `.git` without an index, which such a clone leaves, is an error in the next run too, never taken for a finished checkout.
6. Verify write access by pushing a branch `zab-preflight-<host>` and then deleting it. With `--yes`, a push that GitHub refuses is tried again as the clone is, and so is the deletion: where the checkout exists already, it is the first use of a new key. The advice to add the deploy key again comes only with a refusal, or where GitHub says that the key may only read.

A clone, a test push or its deletion that fails is reported with the line of its output in which git, ssh or GitHub names the cause, redacted (§11.6), not with the first one (`Cloning into …`).

`zab preflight` checks:

- `codex login status`;
- a one-line `codex exec` smoke prompt;
- a one-line `claude -p` smoke prompt on the cheapest model;
- each smoke prompt makes the agent run one shell command, `cat` of a file holding a fresh nonce, and passes only if the reply contains the nonce. An agent that answers but cannot run tools fails (AMI v1's Codex lacked `codex-code-mode-host`, issue #36);
- the git push check;
- math tools present (`gp --version-short` and others);
- free disk space of at least 20 GB.

It writes `~/.local/state/zab/preflight.json`. The smoke prompts use a few tokens; the reason for making real calls is that status commands can report "logged in" with a stale token.

### 13.2 Installation

- From a release tag: `uv tool install git+https://github.com/MathAgents/zulip-agent-bridge@vX.Y.Z` (README, "Install"). `pipx` also works.
- Python ≥ 3.12 is required. `uv` provides it on machines that lack it.
- Releases are tagged `v0.x.y`. The workshop image is built from a tag, and a rollout installs a release's wheel on the VMs (`workshop/admin/README.md` §2).

### 13.3 systemd user units (Linux)

`~/.config/systemd/user/codex-app-server.service`:

```ini
[Unit]
Description=Codex app-server daemon (for zab)
[Service]
ExecStart=%h/.local/bin/codex app-server --listen unix://
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
OOMPolicy=continue
LimitNOFILE=65536
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target
```

`~/.config/systemd/user/zab.service`:

```ini
[Unit]
Description=zab Zulip agent bridge
After=codex-app-server.service
Wants=codex-app-server.service
[Service]
Type=notify
NotifyAccess=main
TimeoutStartSec=1800
WatchdogSec=300
ExecStart=%h/.local/bin/zab run
# zab service install writes the real PATH list (§13.1)
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
OOMPolicy=continue
Restart=on-failure
RestartSec=5
RestartSteps=5
RestartMaxDelaySec=120
KillMode=mixed
TimeoutStopSec=30
[Install]
WantedBy=default.target
```

- Adjust the `codex` path to wherever the install put it. `zab service install` detects it with `shutil.which`.
- The Codex unit is written only if a Codex backend in daemon mode is configured.
- **The Codex daemon's open files** (issue #664). Each Codex thread the daemon has loaded keeps a `lean-lsp-mcp` child and its pipes (#632), so the default soft limit of 1024 is reached: on the test VM, 109 children held 967 files a minute after boot. Its unit sets `LimitNOFILE=65536`, or the user manager's `DefaultLimitNOFILE` where that is lower (1048576 on the AMI). systemd would clamp a higher value to the manager's hard limit itself; the cap is for the reinstall below: a daemon started from a unit without the line has that hard limit, and an unprivileged `prlimit` can't raise a hard limit. The installing process's own limit binds neither, and is not read. The bridge's and the sentinel's units keep the default: the bridge held 15 to 20 files on the test VM, and Claude's processes, its children, end with their turn.
- **A reinstall applies it without a restart.** When an active Codex daemon's unit changed in its `LimitNOFILE=` line alone, as on the first install of this unit over one without it, `zab service install` doesn't restart the daemon, which would end its running Codex turns: it runs `prlimit --pid=<MainPID> --nofile=<n>:<n>` on it, and the daemon's next start reads the limit from the unit. If `prlimit` fails, it prints that the limit applies at the next start (a boot, or `!restart codex`), and `push_config.py` puts that line in the VM's row as a note. Nor does a change to its `OOMPolicy=` line (below), with the limit's or alone: the manager's reload hands the running daemon the policy (systemd 255; DECISIONS, 2026-11-08). Any other change to the unit restarts the daemon, as before.
- **`--keep-codex` restarts no daemon** (#1350). An install restarts or stops a unit in two ways only: an active unit whose file changed in more than those lines (`try-restart`), and a managed unit it no longer writes (`disable --now`). Under `--keep-codex`, a Codex daemon the install would restart or stop is left as it was, its unit too: where either list names a `codex-app-server*` unit, none of those units is written, removed, restarted, enabled or `prlimit`ed, and the install prints one fixed line saying so; it installs the other units as usual. Otherwise it is the install without the flag. `push_config.py --if-idle` passes it: a Codex daemon can run a sub-agent that no idle check sees (§8.4). The daemon then runs on under its old unit beside a bridge of the new release, until a rollout without `if-idle` restarts it (`workshop/admin/README.md` §2.4).
- **What counts as a unit of zab's** (#1435). A regular file with one link that begins with the marker line, read without following a link: the VM's agent can put anything under a unit's name. `install` refuses to overwrite anything else under a name it writes, and leaves alone anything else under another `codex-app-server*` name. `uninstall` stops and removes nothing while one of the units' names holds a link to a file, or a file with another link, whose unit may run: it names it and fails, whether or not that file has the marker, which it doesn't read to see. Anything else there that isn't zab's (a FIFO, a link to `/dev/null`, someone's own file) it leaves, uninstalls the rest and exits 0; where the name is one that `install` writes, it prints a line that names it and says how to stop its unit, which may run on (#1648). A unit outlives its file, the bridge's too, for as long as systemd takes its watchdog's pings. After the reload it takes none where what stands there sets none of `Type=notify`, `WatchdogSec=` and `NotifyAccess=` (no file, a FIFO, a unit of someone's own), and ends the bridge within `WatchdogSec`, 5 minutes; under a changed copy of zab's own unit the bridge runs on until it is stopped. A unit is taken as stopped only where `systemctl is-active` says `inactive` or `failed`. So a changed unit that is `activating`, `zab.service` between two of its restarts say, is given to `try-restart` too, by hand (`zab service install`) as in a plain rollout, which restarts the bridge anyway. `zab doctor --service-env` reads `zab.service` by the same rule: from anything else it takes no environment, runs no check, and fails, with one of two fixed lines (something else there, or nothing), or the system's own error for a file it can't read (#1648).
- **A job killed for memory ends alone** (#997). The agents' commands run in their backend's unit: a Claude turn's in `zab.service`, whose process starts each `claude`, and a Codex turn's in the daemon's. systemd's default, `OOMPolicy=stop`, stops a whole unit when the kernel's OOM killer kills any one of its processes, so an agent's Magma or Sage job killed for memory took the bridge and every Claude turn with it, or the daemon and every Codex turn, until `Restart=` brought it back. Both units set `OOMPolicy=continue`: the job alone ends, and its turn sees it killed. The kernel's OOM killer picks the largest process, which is usually such a job. A background job (§7.14) runs outside both units, in `zab-jobs.slice`, and the kernel is weighted to take it first: `OOMScoreAdjust=500`, 300 above the agents' commands (user services get 200), adds 0.3 × (memory + swap) to its score, about 11 GiB on a workshop VM (32 GiB and 5 GiB), so only a process that much larger than the job goes before it. `OOMScoreAdjust=` can't protect the bridge instead: in a user unit it can't go below the user manager's own value (`user@.service`'s 100; user services get 200), and the agents' commands, its children, would inherit it. The sentinel's unit runs no agent and keeps the default.
- Each listener touches `<state_dir>/heartbeat-<bot>` after advancing its event cursor
  (sentinel progress). Separately, in-memory liveness advances on every listen-loop
  pass and before each handler, including errors. Known poster-queue and rate-limit
  waits renew liveness; arbitrary handler awaits do not. A Zulip outage or 429 storm
  therefore does not trigger a restart. A hung poster queue is outside this detector.
- The unit uses `Type=notify`: `READY=1` is sent only after all bridges start. Startup
  has a 30-minute timeout. Thereafter pings every 75 seconds require every listener
  to be live within 150 seconds; a hung listener causes restart within approximately
  450 seconds. **One hung bot restarts the process**, interrupting other bot turns:
  this trades that disruption for automatic recovery from silent listener hangs.
  Previous-process files cannot renew liveness. Outside systemd only files update.
- End-to-end scenarios 3 and 4 (`tests/e2e/test_scenarios_slow.py`) check both sides on a
  test VM, and pass: a bridge frozen whole with SIGSTOP during a turn is restarted within that
  bound, and a 12-minute Zulip block during a Claude turn causes no restart. That one hung
  listener stops the pings while the others stay live is tested offline
  (`tests/core/test_watchdog.py`).
- **The restarts back off** (issue #806): `RestartSteps=5` and `RestartMaxDelaySec=120` (systemd
  254 or later; the AMI has 255).
  - **Why.** A bridge that dies at every start, as one killed while delivering an answer,
    started again every 5 s, each start with its Zulip requests (its event queues, its catch-up,
    recovery's edits). Now each automatic restart waits longer: 5, 9.4, 18, 34, 64 s, then
    120 s for every one after (systemd 255's `RestartUSecNext`). From the 6th, a loop starts
    the bridge at most once every 2 minutes. A loop that dies delivering an answer then edits
    the status message about once every 2 minutes, and so posts a new one, past the 20-edit
    cap, about every 45 minutes while it lasts.
  - **Never failed.** systemd keeps restarting it. Its default start limit (5 starts in 10 s)
    can't trip at these delays, so a bridge that fails its start while Zulip is down (its
    registration, §7.1) starts again by itself once Zulip answers, at most 2 minutes later, with
    no `!restart`. A start limit would leave it `failed` until a `!restart`, a boot or a start
    10 minutes later, and was taken out for that (DECISIONS, verification log, 2026-11-05). One
    exception is systemd's own: a blocking `systemctl --user start zab.service`, typed by hand
    while the unit waits for its restart, trips that default limit and leaves the unit `failed`.
    `start --no-block`, which `zab service install` runs, `restart` and `!restart` don't. So use
    `restart` or `!restart`. No zab code path or runbook starts the bridge that way.
  - **What sets it back.** Only three things set the delay back to 5 s: a manual start or
    restart of a bridge that is running or stopped, the sentinel's `!restart` (its
    `reset-failed` sets the delay back even while the unit waits, then its `restart` starts the
    bridge at once), and a boot (a woken VM included). A plain `restart` while the unit waits
    starts the bridge at once, but if it fails again the next delay is still the one it had: a
    rollout during a crash loop starts the new code at once all the same. A run that lasted
    doesn't set the delay back. So 2 minutes is also the most that any later automatic restart
    in the same boot, the watchdog's included, waits beyond `RestartSec`. End-to-end scenario 3
    reads that delay as `RestartUSecNext`.
  - **While it waits**, the unit is `activating`, and the sentinel's `!vm` says "bridge
    starting".
  - **A rollout** restarts the bridge with `systemctl --user restart`, which a backoff never
    refuses.
  - **Verified** on systemd 255, the AMI's major version (DECISIONS, verification log,
    2026-11-05). `tests/cli/test_service.py` checks it on a user manager where there is one.
- `zab doctor --service-env` reports systemd's `NRestarts` as `service:restarts`, warning
  on a nonzero count or unavailable manager; it never resets that counter. The journal
  retains the reasons for individual restarts.
- `~/.config/systemd/user/zab-sentinel.service` (issue #204) runs `zab sentinel --config …`
  with the bridge's `PATH` and environment, `Restart=always`, `RestartSec=10`,
  `WantedBy=default.target` (lingering starts it at boot, a waker's start included), and no
  `After`/`Wants`/`BindsTo` on `zab.service`, so that it runs while the bridge doesn't.
  `zab service install` writes it with the others, restarts it on every install (it reads the
  configuration and its code only at start, and keeps no state), and `uninstall` removes it.
  `push_config.py` removes a unit zab wrote before the installed release's own `service
  uninstall`, and after a `service install` that succeeded and didn't replace it (#1435), so that
  an uninstall, or a rollout of an older release, leaves none running. After a failed install
  it removes nothing. It takes the sentinel's unit for zab's by the units' rule above. A link to a
  file, or a file with another link, stays, and `service uninstall` (since #1435) names it and
  refuses; anything else there that isn't zab's stays too, and the uninstall's row says so in a note
  (#1648).
- `~/.config/systemd/user/zab-jobs.slice` (issue #655) holds every background job (§7.14):

  ```ini
  [Unit]
  Description=zab background jobs
  [Slice]
  MemoryMax=75%
  MemorySwapMax=0
  CPUWeight=50
  TasksMax=4096
  ```

  - **Written** by `zab service install` with the other units, its `MemoryMax=` from `[jobs]
    max_memory_percent`, followed by the manager's reload; a value changed by a reinstall
    applies to the running slice from that reload (**VERIFY**, #655 V2). Nothing enables or
    starts it: a job's unit starts it, and it has no `[Install]` section.
  - **No swap.** `MemorySwapMax=0`: on the test VM, with 8 GB of swap, a job past `MemoryMax`
    alone was swapped out and ran on, and with no swap allowed it was oom-killed in 0.3 s (§7.14,
    *Limits*; #655 V2).
  - **Its limits need the controllers.** The user manager delegates `memory`, `cpu` and `pids`
    to its units, as systemd's `user@.service` does by default: on the test VM the slice's
    `memory.max` was 75% of the memory, `cpu.weight` 50 and `pids.max` 4096 (#655 V2). Each job
    is a transient service in it (§7.14), so `zab.service`'s `KillMode=mixed`, a bridge restart
    and `!restart codex` never reach a job.
  - **`uninstall`** disables the services first, then stops the slice, which stops every
    running job (each one's `ExecStopPost` runs), and removes its file, so that it leaves
    nothing of zab running: while the bridge stops, a turn could still start a job, and with
    it the slice again. A stop that fails is said, with the command that finishes it, and the
    slice's file stays, so that its jobs keep its limits and the next `uninstall` retries
    (#930).
- Codex 0.157.1 has its own `app-server daemon start`, which manages a daemon by PID file and advertises no foreground flag, so the unit keeps `codex app-server --listen unix://` (DECISIONS, 2026-09-27, "Daemon subcommand").
- On macOS in Phase 1, run `codex app-server --listen unix://` and `zab run` in terminals, or under `screen`. launchd support is deferred (§18.1).

### 13.4 The waker (opted-in VMs; issue #207)

The waker starts a stopped workshop VM when its owner writes to one of its bots, so that idle
stop can power VMs off without making their owners wait for an organizer. It is a separate
program, `waker run|status|selfcheck` (`zab.waker`, the package's second console script), which the
bridge never imports. It reads each opted-in VM's bots' messages through queues of its own
(messages only), with the bots' keys, and starts only the VMs its config lists, after
refreshing the bridge's owner authorization rules (§5.2) and the VM's EC2 state. One rule is its
own (#1459): a bot whose entry has `allow_user_ids` takes none of its `allow_emails`, so a roster
row's e-mail admits nobody beside its recorded Zulip ID, whichever release wrote the entry. Its
configs are only `push_waker.py`'s, which writes the ID alone once it is recorded, and the e-mail
alone until then. A bot in them is named `codex-<slug>` or `claude-<slug>`, after its row; the waker
refuses a config with any other name (#1407). Its config chooses one of two modes:

- **Starter mode**, on the admin server (ADMIN §1.2): the config, which the admin bots write
  (`!waker on|off`; a `!rollout` refreshes its copies of the bots' keys), names the starter's
  socket and has one `[[workshop]]` table per workshop,
  with its opted-in bots and the channel for failed wakes (`organizers_channel`, which the admin
  bots set to the workshop's `#<ws>-fleet-alerts`). The waker runs as its own user, without an AWS
  credential. It asks `zab-admin-starter` for its VMs' states and starts, and the starter starts
  only a VM of that workshop's fleet: one with the workshop's tags and a `participant` tag, in
  its region. Its status file, every 30 s, gives each workshop's `ready_at`: when its waker last
  served, once it had run a minute; from a poll of EC2 that fails until a read works, it doesn't move
  (#1746). The admin bots report a waker whose `ready_at` is 5 minutes
  old, in the workshop's `#<ws>-fleet-alerts`, `!status` and the console (ADMIN §1.8, #717).
- **Direct mode**, for a deployment without an admin server: the config and the bots' zuliprcs
  are root's, 0600, under `/etc/zab-waker/`, and the waker starts VMs with boto3 and its host's
  role (`workshop/waker/README.md`). One waker serves one workshop: the config's `workshop` key
  is the VMs' `workshop` tag value, and only instances carrying that tag are started. The key
  defaults to `nt-agents-2026`, the example deployment's first fleet, so always set it
  (`push_waker.py --workshop`, whose default is the same).

In both modes the waker keeps one durable one-attempt-per-minute cooldown per VM, which its
bots share. None stands after a start that ended at the read of the VM just before it (§13.4.1), or
that found no starter; nor after two kinds that may have been made, which the next poll or the next
run asks for again (§13.4.3, #1639): a start that the starter never answered, and that of a wake cut
short by the waker's exit. The start asked for again reads the VM first, and is refused unless it is
stopped; and the starter calls `StartInstances` for a VM at most once in 30 seconds, across its
restarts too. So when AWS refused a start just as the starter was killed or the waker stopped, the
next can come 30 seconds after it, not 60; in direct mode, which has no such limit, it can come once
the next run has read EC2.
What the waker's store doesn't take, as on a full disk, is kept in memory until the store takes a
later value or the waker exits (#1639): a cooldown, the record that a notice was posted, and the
states snapshot. The start is asked for, and the notice posted, all the same, each as often as with
the record. None of it outlives the waker: after one that is killed, the next may post a notice once
more within its day, and wake a stopped VM for a recent message that the VM had taken (§13.4.3).
A start without capacity (`InsufficientInstanceCapacity`), one that AWS throttles
(`RequestLimitExceeded`, `EC2ThrottledException`), or one that EC2 fails by a fault of its own
(`Unavailable`, `ServiceUnavailable`, `InternalError`, `InternalFailure`, `ServerInternal`, or an
HTTP 500, 502, 503 or 504 without a code), is tried again after 60 and 120 seconds; after the third
failure, whichever they were, the owner is told in a DM, and the organizers in their channel, with
each try's code (#1639). Both notices say that no start was confirmed, not that none was made: EC2
can answer with such a fault to a start that it makes. A start that AWS or the starter refuses with
any other code, but for those asked for again (above, and §13.4.3) and a VM whose tag or state is
why, ends the wake at once: if the VM still shows stopped, the organizers' channel is told the
code, at most once a day a VM, and the participant nothing (#1746). Successful start requests
receive a channel ⏰ reaction or a short owner DM: on each waiting owner message in a channel, a ⏰
from each bot it mentions, completed or typed, else from each of the VM's bots (§4.5 rule 6.2,
#713), and one DM per wake for the owner's DMs (§13.4.2). No incoming message text is persisted or
logged.

The waker logs each start request at INFO, one line after it, `Wake start:` with its result,
`result=ok` or the error code of a refusal or a failure (one line per retry); and each
wake given up before its request, `Wake not started:` with the reason (the VM no longer stopped
at the wake's own refresh, the owner check refused there, a cooldown begun since the message's
owner check, a VM still stopping after five minutes, or Zulip still unavailable after five
minutes of retries, §13.4.1; and, in one line a VM, messages given up after nine minutes,
§13.4.3); a wake that waits for Zulip has a `Wake delayed:` line at its first failure. Two kinds of message get no line, as
no wake begins for them: one whose sender no bot of the VM allows, and one the cooldown holds
back before any owner check, which is checked first, without a Zulip call (the start that
began the cooldown has its line). The line has the
workshop, the VM, the bot whose owner check let the message count, the message's ID and its
sender's, and why it counts: `why` (`dm`; `mention`, a channel message that names one of the
VM's bots, completed or typed; or `channel`, one that names none), by the copies the waker had
when it wrote the line (a start doesn't wait for the other bot's copy, so a mention of the bot
whose copy hadn't come yet reads `channel`); `seen` (the VM's state in the waker's cache when
the message's first copy came: `stopped` or `stopping`, the VM was down then; another, the
message was kept for a poll that showed the VM stopping or stopped, §13.4.1); `via` (`live`, or
`catch-up`, §13.4.3); and `age` (seconds since Zulip's send time) (#1017):

```
Wake start: workshop=zab-test vm=i-0123456789abcdef0 bot=claude-zab-test message=4321 sender=20 why=mention seen=running via=live age=48s result=ok
```

#### 13.4.1 Wakes

The waker checks its 30-second state cache before owner resolution. A wake waits
up to five minutes for `stopping` to become `stopped`. EC2 discovery uses tag and
instance-ID filters so a missing VM does not prevent other VMs from waking.

To cover a shutdown between state polls, the waker keeps, per VM and in memory
only, each message it sees until the next successful poll: its ID, sender ID and
type, and which of the VM's bots saw it, each with whether the message names that bot: its
queue's `mentioned` flag (a completed mention), or a typed mention of the bot's kind
(§4.5, #713), which Zulip doesn't flag. The waker reads that as the message arrives,
outside code and quotes as the bridge does, and takes a bot's kind from its name's
prefix, `claude-…` or `codex-…`, as `push_waker` names the bots. For the log
(§13.4), also its send time, whether a catch-up fetched it, and the VM's cached
state when its first copy came. Never its text. At most 100 are kept per VM; past that, the oldest message of the sender
with the most is dropped, so another sender cannot push out the owner's. Both
bots' queues see a channel message; their copies merge into one entry, so a
message counts once. If the VM then shows stopped/stopping, the waker rechecks
owner authorization and wakes it without requiring a second message. A poll acts
only on the messages seen before it; one that arrives during its pass waits for
the next poll.

**A VM that is no longer the row's (#1407).** An entry names the VM `push_waker.py` found at `!waker
on`, and keeps it until the next one. At each refresh, the waker counts a VM as its bots' only while
its `participant` tag is the slug in their names (`<kind>-<slug>`), in any case for a VM launched
before slugs, or a spare's (`zab-spare-N`), which a spare handed over by hand keeps. `launch.py` and
`adopt_spare.py` give a row a VM only once no live one carries its tag, so after either the old VM
is terminated or tagged otherwise, and is never started; nor is the new one, which the entry doesn't
name. In starter mode the tag comes with the starter's answer (the starter can't read the
roster). In either mode a wake reads EC2 once more after its owner check, the start request names
the tag that this read gave, and the VM is read again, for that start alone, just before
`StartInstances`: by the starter, or in direct mode by the waker's own EC2 adapter, in the VM's
region. One whose tag has changed since, or that isn't stopped, is refused. EC2 has no conditional
start, so a tag changed between that read and the start goes unseen. Two rows'
entries may name one VM, one of them stale: each bot is judged on its own, and a spare's tag, which
can't say whose the VM is, then counts for neither. When the owner writes to a bot whose VM is gone
or another's, the bot tells them in a DM to ask the organizers for `!waker on <slug>`, and says so
in the organizers' channel, topic `VM wake failures`, at most once a day per row and VM; anyone else
is told nothing. A notice that Zulip refused both
to the owner and in the channel doesn't count. A message fetched at the waker's restart gets it
too. Tags can't show a hand-over by hand (ORGANIZERS §7.2): a broken VM replaced so keeps
its tag, and is started until that procedure's `!waker on`; and a spare that one row was given so,
and then another, keeps its own, and starts for the first row until either row's `!waker on`.

**Wakes at once (#1639).** After a break in a workshop, many participants write in the same minute.
One EC2 read, which covers every VM the workshop's waker may start, serves all the wakes that waited for it to
begin; a wake never takes the answer of a read that was already under way when it asked, so a read
after an owner check is always later than that check. In starter mode the starter's
`DescribeInstances` for the waker keep their token bucket: 20 at once, then 10 a second, of the
100 at once and 100 a second that AWS allows an account in a region for reads by instance ID, so
that a compromised waker leaves the rest to others (#918). Its starts take turns of their own: 3 at
once, then 2 a second. In direct mode the waker makes one start at a time, in turns of half a second
or more. AWS allows an account 5 `StartInstances` at once in a region, then 2 a
second, and fails the rest with
`RequestLimitExceeded`. Other programs' starts, such as `!start`'s and a rollout's, share that limit,
so a start in its turn can still be refused: its wake tries again after a minute (§13.4). The turns are one region's, and one start's turn
lasts until it is sent: its read of the VM is made in it, not before, and slow reads can't bunch the
starts behind them. So the last of N wakes at once waits about N/2 seconds for its start,
and longer when EC2 takes over half a second a read.
The waker's calls, six at once, wait in threads of their own: a name lookup, which each new
connection to Zulip needs, never waits behind the starts (#918).

**The owner check** reads `GET users/me` (the key must be a bot's) and the sender, at each
proposed wake. When the bot's entry holds `allow_user_ids` alone, any
other sender is refused before any request (#1449). A sender whose ID the bot's entry holds in
`allow_user_ids` is read from `GET users/{id}`: one user, whom Zulip's list of all may leave out
(#1093), and not the 2,000 of a large organization for each of hundreds of checks at once (#918).
Only an entry with e-mail addresses, or with neither, reads the whole list, `GET users`, and finds
the sender there. No answer outlives its check, so a user deactivated since
is refused at the next one, and a bot or a deactivated user is refused either way. A read that Zulip refuses
(a 4xx other than a 429, such as `BAD_REQUEST` for an ID it doesn't know), that answers with
another user, or whose `is_active` or `is_bot` isn't a boolean, refuses the sender
(a wake's own check then reads `owner check refused`); a missing
`is_active` is never read as active, there or in the list (#1449). Each such refusal is said once per
ID in the waker's run, whatever came between, as a warning: `Owner check: user <id>:
GET /users/<id> (<why>): refused (workshop=<ws>)`, where `<why>` is
`<code>, HTTP <status>`, `another user's answer` or `no boolean is_active and is_bot`, or
`Owner check: user <id>: GET /users gives no boolean is_active and is_bot: refused …`.

**While Zulip is unavailable (#1022).** A wake checks its owner once more, with
the same reads, just before its start request. When Zulip doesn't answer
that check, or asks for a retry (a 5xx, a 429, a response that isn't JSON, a timeout or a
connection error), the wake tries again from its EC2 refresh, so that a VM started or
stopping meanwhile is seen. It waits 5 s, then twice as long each time up to a minute, within
five minutes from the first failure: the last wait is cut so that its try begins at least 5 s
before they end (when every try fails at once, the tries come 5, 15, 35, 75, 135, 195, 255
and 295 s after the first failure). An owner check Zulip hasn't answered when the five
minutes end is cut off, and none begins that the bot's request budget would hold past their
end, as a 429's `Retry-After` can. Meanwhile the wake stays in flight:
its messages keep waiting, those that arrive join it, and other VMs' wakes go on. Its first
failure is logged, `Wake delayed:` with the reason `Zulip unavailable: <kind>`: the
latest error's class, and for an answer from Zulip, its HTTP status (`ZulipError HTTP 502`).
If Zulip is still unavailable after the five minutes, the wake is given up with `Wake not
started:` and the same reason, and its messages are dropped. A message the owner sends once Zulip is
back wakes the VM. A refusal still ends the wake at once, with no start and no retry: a
`users/me` that isn't a bot, a sender the bot doesn't allow, or another 4xx, such as a
deactivated bot's `UNAUTHORIZED` (`Wake failed`). A check that fails before any wake begins,
as the message arrives or at a poll, keeps the message for the next poll, whatever the
error. Each read that fails so is logged once per VM until a check passes, `Owner check deferred
to the next poll: GET /<path> failed (<kind>) (workshop=<ws> vm=<instance>)`. A bot whose
check failed isn't asked again in a poll's pass over its VM's waiting messages (#1449); the VM's
other bot is, and a message that it allows wakes the VM (#1407).

**While EC2 can't be read (#1407).** A wake whose own read of EC2 fails, or whose start the starter
(or direct mode) answers with `unread`, as it couldn't read the VM just before, starts nothing, and
is logged as `Wake failed`. Its messages wait for the next poll that reads EC2, which wakes the VM,
but for one sent over 9 minutes before that poll, which is given up (§13.4.3).
No start was made, so no cooldown begins; nor does one after a start refused because the VM is
another row's, or up.

#### 13.4.2 Acknowledgments

Wake decisions are per VM (one wake task, one cooldown); acknowledgments are per
message. A message wakes the VM when any of the VM's bots that saw it allows its
sender, including a copy that arrives during another bot's owner check. Every
owner message that waited for a wake is acknowledged once the start request
succeeds: those seen while the VM showed stopped or stopping, those kept while
the cache still said otherwise, and those that arrive while the wake is in
flight. A channel message gets a ⏰ from each bot that will answer it, as each
bot's bridge adds its 👀, in configured order, if that bot allows its sender:
- a message that mentions bots, completed or typed: each of them (#679, #713);
- a message without a mention: each of the VM's bots, as the bridge sends it to
  each (§4.5, "A message without a mention", #713), whatever its topic's earlier
  messages addressed. The waker reads no topic history: #683's lookup went with
  the rule it served. Nor does it see the VM's rule or the topic's record (`last`,
  #878): under `last` too, a stopped VM's bots both react ⏰, and the woken bridge
  routes the message by its record, so a bot it leaves out reacts ⏰ and doesn't
  answer. In a multi-party channel too, where the bridge needs a
  mention: the ⏰ says that the VM is starting, even where no bot will answer;
  likewise for a bot whose agent is not signed in, which stays
  out, and for one whose session in the topic was detached: the waker sees none
  of them.

A DM gets the one notice below, from the first bot, in configured order, that saw
it and allows its sender (`push_waker` configures Codex first). The waker cannot
see sessions, so an unmentioned owner message still wakes the VM. None of the bots
allows the sender: no ⏰. The waker sees the bots of this VM only: a message that
mentions only another participant's bot is one without a mention to it.

The start request does not wait for the second bot's copy of a message, but the
⏰s do: up to 5 seconds, until every bot of the VM has delivered each waiting
channel message, so the order in which the queues deliver does not pick the bots.
All the owner DMs of one wake share one "⏳ Starting your VM" notice, from the bot
that received the first. A message first seen after the start request gets no ⏰; the
bridge's 👀 answers it. If no start request is made (the VM is up, the cooldown,
the owner check, Zulip unavailable for five minutes, §13.4.1), or the start fails (no
capacity, AWS's throttling or a fault of EC2's own, at each of three tries, §13.4) or is refused
(#1746), the waiting messages are dropped.
Where the wake was another row's, those of the VM's own row wait on (§13.4.1). Where EC2 couldn't
be read (§13.4.1), or the starter was away (§13.4.3), none is dropped: all of them wait on. The last
1,024 acknowledged messages are remembered, so a copy that arrives after its ⏰s
adds none, from either bot: no bot adds a second ⏰ to a message. The waker logs
`httpx` and `httpcore` at WARNING only.

#### 13.4.3 Catch-up (#403)

A queue sees only what is sent after it is registered, and the waker registers its queues when
it starts: after each config change (`!waker on|off`, or a `!rollout` with a row whose waker is
on, ADMIN §3, action 4), a deploy or a reboot, and when Zulip drops a queue. On a new config or a
stop by
systemd, the admin server's waker ends without waiting for the starter's answers, so between the
two runs lie systemd's 5 seconds and the new run's start, against the 5 minutes that the catch-up
goes back. After each
registration it fetches what it missed and handles those messages as live ones:
- **From where.** Per bot, the waker stores its mark in its store: the newest
  message up to which it handled every one it saw. A message that still waits
  (for its wake, or for the next poll) holds the mark back, so a wake cut short
  by an exit is caught up again, unless its message is too old when the next
  run fetches (*Too old*, below). It leaves no cooldown, whether its start
  still waited for a thread, was under way, or was to be tried again (#1639); the
  starter finishes a start it has, unless it is stopped too, and refuses the next
  run's once the VM is up. At each start the waker forgets the marks of the
  bots its config doesn't list. A bot without a mark (just opted in, opted in
  again, or its mark damaged) starts from its config's write, 30 seconds earlier
  for the clocks; so does a bot whose mark is past the newest message it has
  received, as the registration says (Zulip's `max_message_id`).
- **Only what is new** (#717). No fetch at all when the registration's newest
  message is the mark. Else from the newest message back, 10 a request, to the
  mark, or to the first message sent before the floor (too old, or before the
  time without a usable mark), the newest 100 at most. Of each message only what
  the waker reads is kept, not its text: the kinds its typed mentions name
  (`@claude`, `@codex`, #713) are read from the text before it goes. Each
  request's answer goes before the next; then they are handled oldest first. Never the messages of the VM's
  own bots, which a negated `sender` narrow leaves out (if Zulip refuses it, the
  waker leaves them out itself): they wake nothing (the owner check refuses a
  bot), and Zulip returns each message with its whole edit history, every earlier
  version and its HTML, which for a status message edited every 10 seconds of a
  turn (before #754) is most of what a fetch weighs.
- **Too old** (#918) is a message sent more than 5 minutes before its bot stopped listening,
  which is this start (its first read of EC2, however often tried, comes after it), or the
  last poll that Zulip answered; and one more than 9 minutes old
  when the bot's catch-up begins, in its turn. The turns of 1,000 bots take minutes, and
  longer when Zulip is slow: a message that its sender still waits for isn't lost to its
  bot's place in the queue. The 9 minutes leave the wake one of the wake monitor's 10 (ADMIN
  §1.2). Idle stop, which waits 10 minutes or more, can't stop a VM within them after it
  took a message in for its agents (a command such as `!status` isn't one). The log says how
  many messages a catch-up left out so, by bot. What a queue that Zulip kept brings has no
  such limit.
- **Bounds.** A message both fetched and queued counts once. At most 8 bots of the process,
  every workshop's, register and catch up at once, their deliveries included, each turn for
  at most 30 seconds, its registration and catch-up together: a registration still going
  then is tried again, a catch-up counts as a failed try. A start more than 10 minutes after
  its message, as after capacity retries, a VM still stopping (up to 5 minutes) or its turn
  among hundreds of starts can be, alerts as unmatched.
- **After an outage of Zulip's** (#918) every bot has a poll to make again, and
  each of those whose queue Zulip kept has its messages at once. So a bot's first
  poll after a failure takes one of those 8 turns, its deliveries included, and
  asks Zulip not to wait for an event, and waits 10 seconds for the answer; if its
  queue is gone, it registers and catches up in the same turn. While Zulip fails it, a bot tries again after 1 s,
  then twice as long each time, up to 30 s or what Zulip asks for. The log has each kind
  of failure once a workshop, `Waker Zulip error (<code>): tried again until it
  passes, said once` or `Waker listener retry (<error>): …`, then `Waker: Zulip
  answers again each of the workshop's bots that had failed`; and a refusal, such as of a key,
  once for each bot it is given to. A bot whose poll still hangs when the others are answered
  hasn't failed yet: if it times out later, both lines come again (#1639).
- **Retries.** A fetch that fails is tried again between the queue's polls, 4
  times in all, 5, 10 and 20 seconds apart at least. Until it succeeds the bot's
  stored mark stays where the catch-up started, so a restart fetches again; after
  the fourth failure it is given up, and what it would have fetched is missed. While
  the bot's polls fail too, it is tried after them, and those tries aren't counted (#918).
- **While the starter is away** (#1639), as at a deploy, which restarts it before
  the waker. A start that finds no starter, that gets no answer (the starter is
  killed, or hangs for seven minutes), or that the starter refuses because it
  recorded one of that VM under 30 seconds before, leaves no cooldown, and its
  messages wait for the next poll or the next run. A message that such a wake left
  waiting, or one that ended because EC2 couldn't be read, is given up at the first
  poll that finds its VM stopped or stopping and the message sent over 9 minutes
  ago, with a `Wake not started:` line; its sender is told nothing. One for which no
  wake has begun yet isn't (the VM showed up when it came, or its owner check
  failed, §13.4.1): it wakes the VM at the next poll that finds it stopped, however
  late.
- **Never for a stale message.** Per VM, the waker keeps the last time it saw it
  pending or running, or asked for its start, in its states snapshot. A message
  sent more than 31 seconds before that time (Zulip's whole second and 30 for
  the clocks) wakes nothing: the VM was up after it, so its bridge has it. A live
  message is never that old, and waits for the next poll as before. A message
  sent after that limit and before the stop (the margin, then one 30-second poll,
  or while the waker was down) can't be told from one
  sent after the stop, and wakes the VM. A sighting or a start request stored
  with a time in the future (a clock set back since) counts as none.

### 13.5 VM commands and the sentinel (issue #204)

`!vm` works in topics (normal addressing) and owner DMs, even without a session.
It answers with the host name in bold, then one line per resource, measured as
for `!usage` below: the §4.6 bar first, so the bars line up and the text after
them may wrap on a phone, then how much is used and what of:
"🟩🟩⬜⬜⬜⬜⬜⬜⬜⬜ 1.4 of 8 CPUs", "… 30% of 32 GB memory", "… 76% of
97 GB disk". CPU use is stated in CPUs, never as a percentage (issue
#441): one decimal, halves up, and plural ("1.0 CPUs"), while a count
agrees with its number ("0.5 of 1 CPU"); only a VM whose CPU count can't be read
shows the share, "18% of CPU". Memory and disk show the whole percent. The memory size is the larger of MemTotal rounded up and the size
sold, read from the online memory blocks (`lsmem`'s total) as the next multiple
of 2 GiB (of 4 GiB above 16) when that is less than 1 GiB more, else the blocks
to the nearest GB. The blocks count only when MemTotal is at least three
quarters of them and `/proc/meminfo` is procfs's own: lxcfs mounts its own file
there, giving a container its limit while `/sys` lists the host's blocks. So the
m7a.2xlarge (MemTotal 30.65 GiB, 31.375 GiB of blocks) says 32, and a container
says its own limit. On bare metal with 64 GiB or more, a partly filled 2 GiB
block counts whole and the label can say a GB or two too many: a known limit,
outside the workshop's VMs, for which `/sys/firmware/memmap`'s "System RAM"
total is the better input. The disk size is the root filesystem's, to the
nearest GB. A configured project on another filesystem adds a line labelled with
its path. A value that can't be read shows "unavailable" instead of a bar. "GB"
means binary gigabytes. A blank line follows; then one status line, in this
order: running turns ("no turns running", "1 turn running"), the machine's
running background jobs when there are any ("2 jobs running", §7.14), uptime in words
("up 2 hours"), the agents' sign-in, merged when they agree ("Codex and Claude
signed in", otherwise "Codex signed in · Claude not signed in"), and
"zab <version>". The sign-in checks run alongside the collection. Channel
replies never show process command lines; owner DMs add the processes using the
most memory or CPU ("Using the most: `sage` 3.2 GB memory, 2.1 CPUs · …", where
`top` would say 210%), then the machine's running background jobs, each with its name,
its topic as a link ("no topic" for an unattached one), its start and its memory, the
unit's `MemoryCurrent` (§7.14). `!usage` ends with one VM line,
`VM: 0.4 of 8 CPUs · memory 10% · disk 41%`, even when backend usage is
unavailable: the busy share of all CPUs over a `/proc/stat` sample, times their
count (the 1-minute load average, capped at the count, where that can't be
read), memory in use as (MemTotal − MemAvailable) / MemTotal, and the
root filesystem as `df` counts it, used / (used + available). `!vm` samples the
CPU for one second; `!usage` for a quarter second, taken while the backend
reports its usage, so it adds at most that to the reply. There is no swap figure
and no raw load average. Collection runs in a worker thread; `!usage` and
channel reports do not scan processes.

**`zab sentinel`** (`zab.tools.sentinel`, unit in §13.3) answers the owner's
`!vm`, `!restart` and `!restart codex` in a one-to-one DM to either bot, by the
bridge's owner rule (`allow_emails`/`allow_user_ids`, else the bot's owner), and
nothing else. For each bot it reads the bridge's zuliprc and registers its own
queue for DMs only. Its `!vm` has the same lines and processes, then one status
line: the bridge's state ("bridge running, last Zulip event 40 seconds ago",
"bridge running, but no Zulip event processed for 7 minutes: send !restart"
after 3 minutes without one, "bridge not running (failed): send !restart",
"bridge starting"), uptime and version; it has neither turns nor sign-in, which a topic's
`!vm` and DM `!status` give. It lists the machine's running background jobs, with their start
and memory but without topics (§7.14): it reads them from the job directories and systemd
(`list-units` and each unit's `MemoryCurrent`, argument lists), never through the bridge, so
that it works with the bridge down. `!restart` replies "🔄 Restarting
your bridge: running turns will be interrupted; background jobs keep running.", runs `systemctl --user
reset-failed` and `restart --no-block zab.service`, and confirms ("✅ Your bridge
is back …") once the heartbeat file moves after systemd shows a new main
process. Within 2 minutes without that it says the bridge is "starting again
but hasn't processed a Zulip event yet" when a new main process is up, and
otherwise that the restart failed. `!restart codex` restarts the
installed `codex-app-server*.service` units (which also ends idle Lean servers
under the daemon at once, #249; the bridge stops each one itself after
`[lean] reap_idle_minutes`, §7.12) and confirms with `is-active`, saying that
background jobs keep running (§7.14). A unit file that
can't be read hides none of the others: they are restarted, and the reply, whether they came back
or not, adds that a `codex-app-server` unit file can't be read and that a daemon of that unit was
not restarted; with no other unit, nothing is restarted and the reply says why (#1648). One restart
a minute across both bots; fixed argument lists only (CONTRIBUTING.md, rule 3); each command
logged with the sender's ID, never the text. While the organizers' hold
`/run/zab-idle-stop.hold` is unexpired (a rollout or a final sync, which may stop
the bridge on purpose: `--lean-reclaim`, `--restart-codex`), both restarts are
refused ("⏸ Nothing was restarted: your organizers are working on this VM …",
which for `!restart codex` says that they may be restarting Codex themselves)
and `!vm` doesn't advise one. An expiry that can't be read or isn't a finite number
counts as an hour from the file's mtime, and none as more than a day from it, for the
sentinel and for idle stop alike. A command it can't carry out (a `systemctl` that
can't be started counts as exit 126) gets a short "⚠️ … failed (…)" reply, and a
`!vm` report that Zulip refuses for good "⚠️ Zulip refused the VM report (…)". It
reads only the heartbeat files, the hold and the job directories (§7.14), and writes only
its marks: idle stop never counts it (`workshop/admin/README.md` §8).

The bridge leaves a one-to-one DM `!vm` or `!restart` to the sentinel when the
sentinel answers it: its mark `<state_dir>/sentinel-<bot>` (JSON: its process
ID, the boot ID, the bot's Zulip ID, when its queue was registered, and since
when it allows each sender) is from this boot, by a live process listening as
this bot, rewritten by a poll within 3 minutes, and both its queue and its
allowing the sender date from at least 5 seconds before the message's Zulip
timestamp. The sentinel answers by the same
rule, so a message the bridge leaves to it is one it answers. It rewrites the mark after every
poll and every reading of the users (at least every 10 minutes; at most once a
minute on a command from a sender it doesn't allow yet), removes it when it
starts and when Zulip drops its queue, and retries a failed poll on the same
queue. A reply Zulip
doesn't take for a transient reason (429, 5xx, no answer) is tried again for
about a minute, then its DM is handled again at the next poll; a restart's own
messages never stop it or run it twice.
Otherwise (no sentinel, one down or deaf, a DM the bridge's catch-up replays
from before the sentinel started, as after a wake, a sender allowed since the
sentinel last read the users) the bridge answers `!vm`
itself, and a `!restart` with "Nothing was restarted: …". So a DM gets a reply,
at worst two, unless the sentinel hangs or dies with it while its mark is still
fresh (up to 3 minutes), or Zulip drops the sentinel's queue before it fetches
the DM. In a group DM, and in a channel, `!vm` stays the bridge's and
`!restart` is no command, as before.

`zab doctor` reports each bot's sentinel by the same mark, the sender's rule
apart, as `<bot>:sentinel`: a warning, never a failure, when the unit isn't
installed or active or the mark isn't one the bridge would trust (§13.1, issue
#588). The organizers see it in `status.py`'s `sentinel` column, and so in
`!status` and the console, from the doctor's read: it reads only the unit's
state and the marks, nothing idle stop counts.

## 14. Observability

- **Logs.**
  - JSON lines in `<state_dir>/logs/zab.log`: rotating, 10 MB × 5 files.
  - Human-readable output on stderr.
  - Each record carries: `ts`, `level`, `bot`, `session`, `turn`, `event` and `msg`.
  - Message contents and agent text are logged only at DEBUG level, and redacted (§11.6).
  - A session's failed reopen (`Session recovery failed: …`), a detached turn's (`Detached turn recovery failed (…)`) and a failed `!status` (`Status refresh failed: …`) name the exception's class. For an error Codex's app-server answered they also give the request's method, the error's code and its message, on one line, redacted and cut as a failed turn's is: `RpcError method=thread/resume code=-32600: …` (#1646). A Codex session opened while its thread closes (§8.4) logs `Codex is closing thread <id>: opened without resuming it`, and its next use how long it waited: `Waited <n> s for thread <id> to close: closed`, `not closed` after 30 s, or `unknown, its read was refused`. A use after the close waits for nothing and logs nothing, unless its read is refused. Uses that wait together stop together, within a second, and each logs how the wait ended.
  - Only the `zab` logger is configured (`zab.core.logging.configure`: INFO, these two handlers, no propagation). Never turn on DEBUG for another library's logger on a VM: `websockets.client` logs every frame of the Codex socket at DEBUG, unredacted, a sign-in error's text included (#1439).
- **Metrics.** Counters are written to the log every 10 minutes:
  - turns started, completed and failed, per backend;
  - Zulip requests and 429 responses;
  - reconnects;
  - the p50 and p95 latency from a message's arrival to its 👀 reaction.
- Interval records have `event="metrics"`, `bot`, `backend`, `window_s` and a
  `metrics` object; counters reset after each emission. A final partial interval
  is emitted on shutdown. Sum counters across bot records to group by backend.
  `turns_completed` means successful native completion; interruptions have a
  separate `turns_interrupted` counter. Delivery retries do not count twice.
  `reconnects` counts backend down→up transitions and successful lost-queue replacements.
- Each successful 👀 also logs `event="ack"`, `message_id` and `latency_s`, measured
  from the monotonic time its event batch arrives to successful reaction posting.
  This includes bridge processing/queue time, not Zulip delivery before the poll
  returns. `latency_e2e_s` measures from the Zulip message's integer-second
  `timestamp` to successful posting using wall-clock time, including pre-poll
  budget stalls. Missing/invalid/future timestamps produce null and increment
  `ack_e2e_unavailable`; clock-skew checks must pass before using this measurement.
  Replayed existing reactions produce no new sample. Unknown arrival
  times count as `ack_untracked`; bounded arrival eviction as `arrival_dropped`.
  p50/p95 use nearest rank over the last at most 10,000 samples in the interval;
  `ack_count`, `ack_samples` and `ack_samples_dropped` expose sample truncation.
  `ack_e2e_p50_s`/`ack_e2e_p95_s` accompany the local `ack_p50_s`/`ack_p95_s`;
  `ack_e2e_samples`/`ack_e2e_samples_dropped` report their separate sample cap.
- HTTP 429s log `event="zulip_429"` and numeric `retry_after`, without response
  bodies, URLs, credentials or message contents. All attempted API calls,
  including failed requests, retries, uploads and event polls, count once against
  the shared budget and `zulip_requests`. Signed CDN downloads are not API calls.
  An in-flight long poll never holds the outbound worker or the request budget.
- For the rehearsal gate, combine retained end-to-end `ack` samples across bots, **not**
  averages of their p95 values. See [the measurement recipe](testing/telemetry.md).
- **Health.** `zab status`, and the DM command `!status` (§4.6). The workshop admin tooling gathers `zab status --json` over SSH (`workshop/admin/README.md` §3).

## 15. Testing

### 15.1 Test layers

| Layer | Runs where | Credentials | Command |
|---|---|---|---|
| Unit (rendering, routing, store, config, parsing) | anywhere, in CI | none | `uv run pytest` |
| Contract (backend adapters against recorded fixtures) | anywhere, in CI | none | `uv run pytest -m contract` |
| Integration (core + fake Zulip + fake backends) | anywhere, in CI | none | `uv run pytest -m integration` |
| Live backend (real CLI, no Zulip) | a development machine with the CLI | its agent login | `ZAB_LIVE=codex` or `ZAB_LIVE=claude` `uv run pytest -m live` |
| Live end to end (real Zulip dev channel) | either machine | a dev bot in the `zab-dev` channel only | `ZAB_LIVE_ZULIP=1 …` |
| End to end (`e2e`: a wheel deployed to a test VM, driven as a test user; `tests/e2e/`) | the machine that operates the test VM | the test users' and the test participant's bots, the test infrastructure's AWS access | `uv run --with boto3 python tests/e2e/run.py` (sets `ZAB_LIVE=e2e`) |
| Admin end to end (`admin_e2e`: a test admin server; ADMIN §7) | the same | the same, and the test admin server's | `ZAB_LIVE=admin-e2e uv run --with boto3 python tests/e2e/admin/run.py` |

Offline, `pytest` skips every `live`, `e2e` and `admin_e2e` test. The live and end-to-end suites never run in parallel (`-n`): their scenarios share one VM and run in order. Tests post only in the `zab-dev*` channels and the test participant's channels (§15.3), and never as a real person's account.

### 15.2 Fixtures and fakes

- **Codex.** `zab dev record-codex` connects to the real daemon, runs a scripted scenario, and writes the JSON-RPC transcript to `tests/fixtures/codex/<version>/<scenario>.jsonl`. It uses a scratch repo under `/tmp`.
  - Scenarios: a simple turn; a command with an approval; a steer; an interrupt; resume after a disconnect.
  - `testing/fake_codex.py` replays such transcripts over a socket, or over stdio. Its `FakeAppServer` is a scripted app-server over the daemon's socket, keeping threads and turns in memory (`thread/fork` included, #202), so the real backend and the core run against it offline; a test checks its wire against the pinned schemas, with the requests' params closed so that an unknown field fails.
- **Claude.** `zab dev record-claude` does the same with the real `claude -p` and writes `tests/fixtures/claude/<version>/<scenario>.jsonl`.
  - Scenarios: a simple turn; a tool use; an error; a permission denial.
  - `testing/fake_claude.py` is an executable script that replays a fixture chosen by an environment variable. Tests point `backends.claude.binary` at it.
  - `docs/testing/claude-fixtures.md` says how to record them on the test VM at the pin.
- **Zulip.** `testing/fake_zulip.py` is an in-process ASGI or `httpx.MockTransport` fake implementing the endpoints in §4.10.
  - It supports event queues, 429 injection and `BAD_EVENT_QUEUE_ID` injection.
  - It keeps its messages in memory so tests can assert on the transcript.

Fixtures must be scrubbed of tokens, personal paths and the account's own figures (how much of its limits it has used, when they start again, its credits, its plan) before they are committed. `zab dev scrub` does this; review its output.

### 15.3 Dev environment

Live acceptance tests need human senders, several bots and several channels. The maintainer sets up the following in the Zulip organization the tests use:

| What | Details |
|---|---|
| Two human test users, `zab-tester` and `zab-tester2` | Ordinary member accounts, not a real person's. `zab-tester` is in the `allow_user_ids` of every dev bot; `zab-tester2` is not (AT-7). Each development machine gets `zab-tester`'s API key in `~/.config/zab/tester.zuliprc`, and `zab-tester2`'s in `tester2.zuliprc`. A test driver in `tests/live/` uses these accounts to post and react like a person. |
| Dev bots | Per development machine: one for its backend (`Codex · dev-<machine>`, `Claude · dev-<machine>`), one spare for AT-7's "another bot", and 5 soak bots on one machine for AT-23 (fake backends). Their allowlists are set explicitly. |
| Channels | `#zab-dev` (private; testers and dev bots); `#zab-dev-2` (private; same members, for AT-9's move). `#zab-dev-public` (public, for AT-8) was archived on Oct 26, 2026, since a public channel is visible to every member of the organization; the live tests skip AT-8 (§17), and none of them unarchives it or creates a public channel. |
| A test VM | A workshop VM of a test participant, with its own bots, channels and repository, launched from the workshop image and tagged as test infrastructure. The end-to-end suite deploys the wheel under test to it and posts as the test users. AT-21 needs a fresh Ubuntu 24.04 VM with both CLIs signed in. What `!model` and `!effort` answer is checked there by hand: `docs/testing/model-and-effort.md`. |

Credential files for test users and dev bots live only on the development machines and the test VMs, never in git.

## 16. History

*This section is history, kept as a record.* The bridge was first built for a workshop for 35 number theorists on October 9–10, 2026, by the maintainer, with coding agents doing much of the implementation and review, on this plan. The acceptance tests (AT-n) are in §17. The releases since are in CHANGELOG.md, and §18 lists what is still deferred.

| Milestone | Due | Contents | Done when |
|---|---|---|---|
| **M0** | Mon Sep 28 | Package skeleton and the `cli.py` dispatcher, including the `zab dev` and tools hooks (§13.1). Then config (§5), store (§6), Zulip client and poster (§4.10), fake Zulip, `zab init`, `zab doctor` (partial), CI. | Unit tests pass. `zab doctor` authenticates a dev bot. |
| **M0** | Mon Sep 28 | Any `contract:` PR needed after a close reading of `types.py`; Claude driver `zab dev claude-turn`; `zab dev record-claude` and `zab dev scrub`; scrubbed fixtures; `render/markdown.py` (§11.2, §11.5–§11.7) with table tests; `workspace/local.py`; the `workspace/git.py` snapshot, diff and GitContext (§10.4–§10.6) | Fixtures committed. Rendering and git unit tests pass. |
| **M1a** | Tue Sep 29 | `render/links.py` (§11.3, §11.4); `render_diff` (§11.8); a complete `WorkspaceManager`: `prepare` (with worktrees), `save_attachment`, `check_upload` | Unit tests against a temporary git repository and a fake upload callback cover the logic of AT-12, AT-13, AT-19 and AT-22 |
| **M1** | Wed Sep 30 | Router, SessionActor and turn lifecycle, including held messages (§7.3, §7.5); card, status and approval messages (§7); Codex backend (§8), including approvals, steering, interrupt, restart recovery and co-presence; the renderer and `WorkspaceManager` wired in | AT-1 to AT-3, AT-5 to AT-10, AT-12 to AT-14 on a Codex development machine, against the `zab-dev*` channels (§15.3) |
| **M1b** | Wed Sep 30 | Workshop tools: `zab setup-repo` and `zab preflight` (§13.1). `workshop/ami/` build script and `workshop/aws/launch.py`, `teardown.py`, which the maintainer runs. Tag `v0.0.2`: the tools work, the bridge does not yet. | The image is built from `v0.0.2` on Thu Oct 1 |
| **M2** | Sat Oct 3 | Claude backend integrated (§9); `zab service install` (§13.1, §13.3), workshop profile (§5.3), attachments (§10.3). Tag `v0.1.0rc1`. | AT-4, AT-11, AT-15, AT-16 and AT-19 on the development machines; AT-21 on a fresh VM (§15.3) |
| **M3** | Mon Oct 5 (dry run with colleagues; go/no-go) | Hardening: reconciliation (§7.8.2), rate limits (§4.10), `!handover`, `!attach`, `!diff`, `!file`, `!queue`, redaction; soak test; admin scripts (`workshop/admin/README.md`). | All of AT-1 to AT-23. The dry run passes the go/no-go criteria. |
| Freeze | Tue Oct 6 | Tag `v0.1.0`. The rollout (`workshop/admin/README.md` §2) upgrades every VM to it; the image is not rebuilt. | — |
| Rollout | Wed Oct 7 | Bots, channels, configs, upgrade to `v0.1.0`, services, run by the maintainer with the admin scripts (`workshop/admin/README.md`) | `zab doctor` green on all VMs |
| Workshop | Fri Oct 9 – Sat Oct 10 | | |
| **M4** | from Oct 12 | Phase 1b (§18.1) | — |

Between Oct 6 and Oct 10, only fixes for bugs found in the dry run or on the VMs were allowed, each in its own pull request, each approved by the maintainer.

## 17. Acceptance tests

Unless stated otherwise, run them in a private channel mapped to a scratch repo, with the owner's account.

| ID | Test | Expected result |
|---|---|---|
| **AT-1** | New session: in a new topic, post `@**Codex · laptop** list the files and summarize the README`. | Within 5 s: 👀 reaction, card, status message. Final answer posted; the card is never edited. `codex resume <id>` in a terminal shows the same conversation. |
| **AT-2** | Follow-up: a second message in the same topic, without a mention. Then, in a new topic of a single-human channel, a first message without a mention, and its follow-up. Then, in another new topic, a typed `@codex` (plain text, not Zulip's typeahead), and a follow-up without a mention. | It continues the same native session of the agent that was mentioned, and the VM's other signed-in agent answers it too, in a new session (#713). Each of the VM's signed-in agents answers the new topic's message and its follow-up (#687). Only Codex answers the typed mention; each answers the follow-up after it (#713). |
| **AT-3** | Steer (Codex): a message sent while a turn runs. | ↪️ reaction; the thread history shows it as a user message inside the running turn. |
| **AT-4** | Hold (Claude with `steer = false`, §9.7): two messages sent while a turn runs. | Both get ⏳; they are delivered as one coalesced turn (§7.5) after the running turn completes. |
| **AT-5** | Stop: `!stop`, or 🛑 on the status message. | The turn ends within 15 s; the status message shows ⏹. |
| **AT-6** | Codex's approval policy (§7.6): `!new --approval on-request` with a prompt, then `!new --approval never` with it. | The first starts no session, and its line says why and names the second; the second runs. |
| **AT-7** | Non-owners: messages from another human and from another bot in the topic. | Ignored: no reaction, no delivery. |
| **AT-8** | Public channel: mention the bot in a public channel. Covered offline, with a fake public channel (`tests/core/test_bridge.py`, `tests/core/test_router.py`); the live tests skip it, since the dev organization's public channel is archived (§15.3). | One refusal message; no session created. |
| **AT-9** | Rename and move: rename the topic, resolve it, move it to another private channel, then post there. | The session continues; the Codex thread name follows the rename. |
| **AT-10** | Restart (Codex): kill `zab` during a turn and restart it. | The final answer is posted exactly once; the status message is finalized. |
| **AT-11** | Restart (Claude): kill `zab` during a turn and restart it. | The status message reads "interrupted by bridge restart". The next message resumes the same session id. |
| **AT-12** | Links: answers that reference a tracked, pushed file with a line number; an unpushed text file; an unpushed file of another type; a PNG plot. Then again with the file server on (§10.7). | GitHub permalink at the pushed SHA with a line anchor; the text file uploaded as `<name>.<ext>.txt` (§11.3); a code span with *(local)*; uploaded image that previews inline. With the file server, the pushed and unpushed files link to the turn's snapshot. |
| **AT-13** | Math: an answer containing `$x^2$`, `\(a\)`, a multi-line `$$` block, `\[ \]`, `$100 and $200`, and a code block containing `$`. | Correct Zulip math for the first four; the prose dollars and the code block unchanged. |
| **AT-14** | Mentions: the agent is asked to write `@**all**`. | Nobody is notified; the text appears as code. |
| **AT-15** | Long answers: one of about 15 000 characters with a code block that straddles a split point, and one of about 45 000 characters (more than 4 × (`max_message_length` − 200)). | The first is posted as (1/2) and (2/2), with the fence closed and reopened. The second is posted as its first part plus an uploaded `.md`. |
| **AT-16** | Attachments: upload a PNG and a CSV with a message. | Both files are saved in `.zab/inbox/`; the agent can describe the image and read the CSV. |
| **AT-17** | Rate limits: the fake Zulip returns 429 during a busy turn. | Backoff, no crash; status edits coalesce; the final answer is still delivered. |
| **AT-18** | Event queue loss: inject `BAD_EVENT_QUEUE_ID` and send two messages during the gap. | Re-register; each message is processed exactly once. |
| **AT-19** | Worktrees: two concurrent sessions in worktree mode in one project. | Separate branches and directories; no interference. |
| **AT-20** | Handover: run `!handover`. | `HANDOVER.md` updated, committed and pushed; the answer includes the commit hash and a permalink. |
| **AT-21** | Fresh install: on a fresh Ubuntu 24.04 VM (§15.3), with both CLIs logged in, follow the README using the current tag. A person runs this. | `zab doctor` (including `--service-env`) is all green within 10 minutes, and AT-1 passes with the service running. |
| **AT-22** | Secrets, run only against fake Zulip and a temporary `HOME` containing **decoy** files (`.env`, `.codex/auth.json` with fake contents): `!file .env`, `!file ~/.codex/auth.json`, and an answer containing a fake `sk-ant-…` key. | Both uploads refused; the key is redacted. Never run this with real credentials present (CONTRIBUTING.md, rule 2). |
| **AT-23** | Soak: 5 bridges × 3 concurrent sessions × 30 min against the real `zab-dev` channel, driven by fake backends. | No lost or duplicated messages, no unhandled exceptions, stable memory, no 429 failures that go unrecovered. |
| **AT-24** | Two humans and their bots share a private channel. One person posts; the other mentions their own bot to use the discussion, then posts unmentioned chat. Repeat with `multi_party=false` and a single-human channel. | Only owner mentions trigger in multi-party mode, a typed `@claude` or `@codex` included (#713); prior discussion has role labels, controls/asides/own output are absent, clipped context has a full local transcript, and accepted input advances the cursor. In the single-human channel a message without a mention reaches each of the VM's bots; with `multi_party=false`, only the bots with a session in its topic (§4.5). It needs two people, live. |

## 18. Deferred work

### 18.1 Phase 1b (M4, after the workshop)

- **Backfill.** Import historical sessions as resolved topics in per-project archive channels:
  - Codex rollouts from `~/.codex/sessions/**/rollout-*.jsonl`; Claude transcripts from `<config_dir>/projects/*/*.jsonl`, for all accounts.
  - One message per turn, containing the prompt, the final answer and a spoiler with the tool summary, with the original timestamps in the text.
  - Rate-limited to fit within the Zulip limits. Resumable.
- **Automatic mirroring** of terminal-started Codex threads into their project's channel (config flag).
- **Account moves.** `!account NAME` moves a Claude session to another account by copying its transcript, then resumes it there.
- **Platform.** launchd service install for macOS; cross-user isolation where the agent has an account of its own (§12.3).

### 18.2 Phase 2

- **Native catch-up in shared topics.** Several agents and several people can share a topic, with explicit addressing, attribution and loop prevention, and each agent gets what it missed as quoted context in its prompt (§4.5). Left: passing that context natively (for Codex, `thread/inject_items`).
- **Interactive Claude approvals** through a permission-prompt MCP tool that talks to the bridge over a local socket. The core's side of approvals went with #1520 (§7.6), and would come back with them.
- **Live Claude co-presence** through Claude Code channels, once they leave research preview.
- **Topic operations.** Splitting a topic in place. (Forking a session into a new topic, `!fork`, is implemented: §7.11.)
- (**A viewer** for unpushed files is built: the file server, §10.7, for anyone with a link. A large diff is uploaded, §11.8.)

---

## Appendix A. Canned prompts

### A.1 Bridge context

Passed as `SessionSpec.context_prompt`. For Claude it goes in `--append-system-prompt`. For Codex it goes in `developerInstructions`, and, after a reopen or in a fork, also into a `<zab-context>` prefix on the first input (§8.4, §8.8).

```
This session is mirrored to a Zulip topic by zab. Your final message is posted as the
answer; make it self-contained. When you mention files in your answer, give their paths relative to
the repository root (for example fermat_little/README.md:1), not relative to a subdirectory.
Use $$...$$ for inline math and fenced math blocks for display math. Save images/PDFs inside
the repository and mention their paths. Attached files are under .zab/inbox/. Never print secrets.
Follow the repository's instructions about committing and pushing. Other agents may share this
topic; a message that mentions you is addressed to you, even when it also mentions another agent.
```

With `bridge.multi_party` on (the default), one more line follows (§4.5, "Multi-party channels"):

```
Other participants and their agents may be in this channel; act only for your user, and do not answer questions addressed to others unless your user asks.
```

The text is `zab.core.creation.CONTEXT`. The bridge passes it, with that line, to every session it creates, reopens, attaches or forks. On the workshop VMs the agents' own instructions (`~/.codex/AGENTS.md`, which `~/.claude/CLAUDE.md` imports) say more, and are installed by the rollout (`workshop/admin/README.md` §2.2).

### A.2 Handover (`!handover`)

```
Update HANDOVER.md at the repository root so that someone new (a person or a fresh agent session) could
continue this work without this conversation. Include: the goal; the current state (what works, what does
not); the key decisions and why; the open problems and next steps; the exact commands to reproduce the main
results; and pointers to the relevant files. Keep it under about 150 lines. Then commit HANDOVER.md together
with any other finished work and push. End your reply with a short summary, the full commit hash
(`git rev-parse HEAD`) and the path `HANDOVER.md`.
```

The last sentence names the hash and the path explicitly: with "reply with a short summary and the commit hash", haiku left the hash out in three of four live runs (2026-10-03), and the path in backticks is what the renderer turns into the permalink (§11.3).

### A.3 A background job ended (issue #655)

The report turn's prompt (§7.14): one line per job whose end the post reports, then the request once.

```
[zab: a background job ended] `rank-search`, started 2026-11-21 14:02 UTC in this topic (`python3 -u search.py --bound 1e7`), finished at 16:15 UTC: exit 0 after 2 h 13 min. Its log: /home/agent/.local/state/zab/jobs/3f9c2a7b1d4e/output.log (`zab job status rank-search` shows its last 20 lines).
Read what the job left, and report the result to the user briefly, as the answer to what they asked. Start nothing new unless they asked for it.
```

- **Each line** gives the job's name, its start, its command (the argument list on one line, secrets redacted and control characters escaped, newlines included, cut at 200 characters, as a padded code span: `presentation.code`), its end as the end post words it, and its log's path.
- **No log text.** The prompt arrives as the user's message, and a job's output is no more trusted than any tool's: the agent reads the log with its own tools, where its output is a tool result.
- **A job lost at boot** gets no report turn. Its note, which waits for the next turn a person's message starts (§7.14, *Notes that wait*), has the same first line, ending "was cut off when the VM stopped; zab doesn't restart it. Its log: …", and no request.

### A.4 A conversation that is gone (issue #1811)

Put before the prompt of a Claude turn that finds its session's transcript gone (§9.8), with the channel's id and the topic's name as it is, a "✔ " included, quoted for a shell:

```
[zab: your own record of this conversation is gone. The command below has the topic's messages, not what you had read in files or seen from commands: read again what you need.]
zab history --channel 42 --topic='fix parser'
```

## Appendix B. Message templates

### B.1 Card and `!session`

The card is posted once and never edited, including on settings/state changes or
detach. Keep `card_message_id` as the anchor for topic moves/renames/deletion (D7).
The marker is unchanged, so existing and new cards remain recognizable to the
router, allowlist bypass, and peer-context filter.

```
**zab session** · 🤖 Session started. Write in this topic to continue (mention me if others are in the channel); !help lists commands, !session shows details.
```

A fork's card (§7.11) links back to the topic it was forked from:

```
**zab session** · ⑂ Forked from #**channel>topic**, with its conversation through its last completed turn and its files, on a branch of its own. Write in this topic to continue (mention me if others are in the channel); !help lists commands, !session shows details.
```

The card of a fork that joins another bot's fork of the same message (§7.11, #712):

```
**zab session** · ⑂ Forked from #**channel>topic**, with its conversation through its last completed turn, in the files and on the branch that this topic's other agent works on. Write in this topic to continue (mention me if others are in the channel); !help lists commands, !session shows details.
```

`!session` posts backend/machine and native id; workspace, mode and branch;
current model/effort from effective_settings where available, approvals, sandbox
and account; state, turn count and known session tokens (unknown if unreported).
The last line is explicitly for SSH users and uses the backend's resume command,
including Claude account/CLAUDE_CONFIG_DIR and concurrent-use guidance. Details
are never mistaken for an anchoring card. Detach cleanup advice is a new reply.

### B.2 Status message

While running:

```
⏳ **Working** · started <time:2026-11-02T14:03:00+00:00> · 3 actions · model default · effort default
- ✅ `pytest -q` (exit 0, 12 s)
- ✅ edited `src/parser.py`
- ⏳ `python scripts/search.py --bound 1e6`
Plan: ☑ reproduce · ◐ fix parser · ☐ add test
> The parser drops the last field; fixing it, then a test.
>
> Now running the search up to 10^6, about 5 minutes; I will check it every minute.
```

The quote holds the agent's last three notes, newest last, a paragraph each, so that markup a cut left open in one cannot reach the next (§4.9).

When finished:

````
✅ **Done** · 3m 02s · 9 actions · ` claude-fable-5-2 ` · effort ` high `
Tokens: in 60 · cache write 15.3k · cache read 179.5k · out 1.4k
```spoiler Actions
1. ✅ `rg -n parse_header` …
…
```
````

The status message of a Claude turn that started without the conversation, its transcript gone (§9.8, #1811), says so under these lines, while it runs and when finished, and under the notice of a restart that ended it (§7.8.1):

```
⚠️ Claude no longer has its own record of this conversation, so this turn starts without it. Claude can read this topic's earlier messages.
```

Other first-line variants: `⏹ **Stopped**`, `❌ **Failed**` (without the kind, which the note in the answer gives in words, §7.9), `⚠️ **Error**` (the session failed during a running turn) and `**Backend reconnecting**` (§7.8.3). A turn that has ended but whose answer is not yet posted shows how it ended, never the session's `error`.

The status message's first line, alongside the turn's start (running) or duration
(finished) and action count, shows that turn's model and `effort <value>` on both
running and final statuses.
`TurnStarted` optionally carries `model`, `effort`, `effort_supported` and `lost` (§9.8);
backends may repeat it for the same turn when initialization resolves the values.
A repeat with `moved` (issue #1941) says that the agent's program had another model answer. The
core keeps it by the turn's native id (`turn_moved:`) and shows it after the turn's model, which
stays: `` `claude-fable-5-2`, changed by Claude Code to `claude-fable-5-1` (flagged by safeguards as
`cryptanalysis`) ``. It gets no edit of its own (§4.9): the next one, the summary at the latest,
shows it.
Persist a per-turn snapshot. Later `!model`/`!effort` changes affect `!session` and the
next turn, never a previous turn's status. Unknown model/effort display as
`model default`/`effort default`; `effort_supported=False` omits effort entirely.
For Claude, model and effort support come from that turn's `system/init`, and until
it names a model, the model zab expects (§9.1, #1085); effort
comes from the actual CLI argument, not the model's prose. For Codex, use the
turn's reported model/effort and resolved thread values where needed.

The tokens line (issue #1099) is the turn's own counts, from `TurnCompleted.usage`, in the
summary's one final edit, never an edit of its own. `in` is the fresh input: the input less the
cache's reads and writes. Claude's come from the turn's last `result`'s `modelUsage`
(`inputTokens`, `cacheCreationInputTokens`, `cacheReadInputTokens`, `outputTokens`), summed over
its models: unlike `usage`, the main loop's alone, it has the sub-agents' calls (review of #1101).
It adds up over the process, a turn's, from what the CLI restored on `--resume`, which the turn's
counts leave out, per model (#1105): at the process's first `result`, a model's input counts
restored are its `modelUsage`'s less those of the API calls it made streamed so far (each
`assistant` record's `message.usage`, by message id, and `message.model`). For a model with
restored input, the output (and thinking) restored is its `modelUsage`'s less that result's
`usage`'s (the whole main loop's) when every main-loop call streamed so far was that model's,
and otherwise less what its calls streamed (review of #1107). The counts are exact unless,
before that result, a sub-agent of a restored model or a main loop that changed models ran, or
the CLI made calls it doesn't stream (its own helper calls, such as a title or a
classification on a small model): those count as restored, so the error is an undercount,
never an overcount. Without `modelUsage` counts, `usage`, summed over a steered turn's
results. Codex's from its `thread/tokenUsage/updated` totals at the turn's end less those at
its start, with no cache write (its `cacheWriteInputTokens` was 0 in every 0.157.1 recording, and
the schema doesn't say whether `inputTokens` includes it). No line when the backend reported no
counts, or only zeros. Never a cost: `total_cost_usd` is a list-price estimate, and a subscription
isn't billed per token.

### B.2a Diff message

Posted after the final answer, and before the `!login` line of a turn that lost its sign-in (§4.6, §11.8): one visible line, then one spoiler.

`````
Changes: 3 files (+40 −12), 1 new: [turn4.diff](/user_uploads/…/turn4.diff)
```spoiler Details
- [`proof/Solution.lean`](https://files.<domain>/<repo>/<sha>/proof/Solution.lean) new, +30 -0
- `src/foo.py` +10 -12
- `.env` changed (contents hidden)
```
`````

With a small patch there is no upload link, and the patch follows the list inside the spoiler, in a ```` ```diff ```` block.

### B.3 (removed)

The approval message, which no release since #1520 posts (§7.6).

### B.4 Bridge notes

The marker of §4.9 (issue #677), then the note. Claude Code's denial of `cd … && echo a; rm -f runs/*` in `bypassPermissions` (§9.4):

````
⚠️ **Bridge** (not Claude): Claude Code, the program Claude runs in, blocked this command under its safety rules. It needed approval, which can't be given from Zulip, so it did not run. Claude was told and can carry on.
- ` cd /home/agent/work/demo/search && echo a; rm -f runs/* `
  Claude Code's reason: ` Dangerous rm operation detected: '/home/agent/work/demo/runs/*' This command changes directories before the removal, so the relative glob target cannot be statically resolved. This requires explicit approval and cannot be auto-allowed by permission rules. `
````

Several denials of one result say "blocked these 2 commands" (or "actions", when one of them is not a `Bash` call) and "They … so they did not run", with a line each. A denial whose `tool_result` gives no reason, such as one in `dontAsk` mode, has no reason line.

The other notices and a ⚠️ line:

```
⚠️ **Bridge** (not Claude): Claude Code, the program Claude runs in, is using an API key (source: ` ANTHROPIC_API_KEY `) instead of a Claude account sign-in.
⚠️ **Bridge** (not Claude): Claude Code, the program Claude runs in, used a third-party provider for this turn: ` bedrock `.
🔧 **Bridge** (not Codex): Codex asked for something the bridge can't do from Zulip (` item/tool/requestUserInput `), so the bridge declined it. Codex was told and can carry on.
⚠️ **Bridge** (not Codex): Codex reported an error outside a turn: <message>
⚠️ **Bridge** (not Codex): Codex reported a sign-in failure outside a turn. This agent isn't connected to your ChatGPT subscription yet: send me !login in a direct message.
⚠️ **Bridge** (not Claude): This session needs recovery; use !status to retry.
⚠️ **Bridge** (not Claude): This looks like a network error, or an error at the model's service. Send your message again in a minute. The error: <message>
⚠️ **Bridge** (not Codex): other: <message>
```

## Appendix C. References

- Codex app-server README (pinned version): `codex-rs/app-server/README.md` in `openai/codex`
- Codex authentication, including device-code login: https://developers.openai.com/codex/auth
- Claude Code headless mode and CLI reference: https://code.claude.com/docs (pages "headless" and "cli-reference")
- Claude Code authentication: https://code.claude.com/docs/en/authentication
- Claude Code legal and compliance (the credential rules): https://code.claude.com/docs/en/legal-and-compliance
- Zulip REST API: https://zulip.com/api/ (pages "Register an event queue", "Get events", "Send a message", "HTTP headers" for rate limits)
- Zulip markdown, including math and spoilers: https://zulip.com/help/format-your-message-using-markdown
- Prior art: `tijszwinkels/mattermost-agent-bridge` (channel per session, held-message coalescing), `RuslanAtakyan/tg-agent-bridge` (topic per session), `kcosr/codex-threads` (shared app-server daemon)
