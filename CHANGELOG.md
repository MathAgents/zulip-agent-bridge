# Changelog

## 0.2.30

What is new since 0.2.29, for a workshop's organizers first:
- **New file links of a repository with a lot of data open again.** One may say for some minutes that
  the file server is still fetching the repository, and then it opens, where it could answer `Not
  found` for good.
- **The server's bot says when the files host's disk fills,** and when that host can't fetch some
  repositories.

**Upgrade notes.** From 0.2.29, in this order: the server, then the files host. **The VMs need no
rollout.** An answer other than the one given here is a reason to stop there.

- **The server, in-band, at any hour** (ADMIN §1.6; BOOTSTRAP §13.4, *Each release*). Review the
  published tag with 0.2.29's own `deploy.sh --review <commit> --since v0.2.29`, then send
  `!upgrade-server v0.2.30 sha256=<the review's SHA-256>` to the global admin bot.
  - **The plan** says `render_policy.py: unchanged since v0.2.29` (no IAM policy changes), `files
    host: its code changes since v0.2.29 (…)` and `privileged files changed: 2`: `pyproject.toml` and
    `uv.lock`, each by the version alone. No `admin.toml` key is new.
- **The files host: `!upgrade-files v0.2.30`** to the global admin bot, once the bots are back after
  the server's `✅` (ADMIN §1.6). It takes some 10 minutes, and links open meanwhile, but for a
  second or two as the service restarts. A host that takes no update from Zulip gets this one by hand
  (`workshop/files/README.md`, *Updating a running server*).
  - **When:** on a host bootstrapped with a release before 0.2.27, which has no needrestart drop-in,
    not from 05:45 to 07:30 of its clock (UTC), nor in the first 90 minutes after a boot (the same
    file, *Library updates*).
  - **It needs 2 GiB free on the host's disk,** and finds that out by itself: with less, the release
    it tests fetches nothing, the result ends `refused: …`, and the release before goes on serving.
    *A full disk*, in the same file, says how to look and what to do.
  - **A fetch under way as the service restarts is cut off,** and the next visit of that repository's
    links starts it anew. What earlier fetches left on the disk is removed at that start.
  - **After its `✅`,** `!version` goes on with `files host: zab v0.2.30+… · up to date · <n> GiB
    free`, and with `· can't fetch <n> repositories` where that is so. Before it, the line reads `zab
    v0.2.27+… · differs`, and the bot has no numbers to warn of.
- **The VMs: nothing to do.** Of what this release changes, a VM runs `zab share` alone, and only its
  words change. One on 0.2.29 shares files as before. Until some later rollout, where the file server
  is still fetching the repository, its `zab share` says `HTTP 503` and `try again in a minute`, and
  its `zab share --revoke` may say that the server still serves a link, when the server only can't
  tell yet.
  - **A VM launched from now on** gets this release at its workshop's first rollout, `!rollout v0.2.30
    all`. An image made for 0.2.29 is right for it: Codex, Claude Code and all else that the image
    holds are the same.
  - **No step of this release needs `!trust-fix` or `restart-codex`,** and none needs a new image.
- **Going back to 0.2.29** is by hand, for each of the two, since neither command installs an older
  release: the server by BOOTSTRAP §13.4, the files host by *Rollback* in `workshop/files/README.md`.
  The older files host reads all that this one wrote.

**Changes since 0.2.29**

**The admin server**

- The server's bot says in its channel, topic `files host`, when the files host has less than 5 GiB
  free, again when it has less than 2, where new file links stop opening, and when it can't fetch
  some repositories; `!version` shows both numbers, also when the host serves no update status
  (#2022). Nobody was told before new file links stopped opening. It needs `files_host_url` in
  admin.toml, and a files host of this release.

**The files host**

- `/_zab/health.json` answers the disk's free space, in whole GiB, and how many repositories the
  server hasn't been able to fetch for ten minutes or more (#2022). Anyone can read it, so it names
  no repository: the journal does.
- A repository whose fetch takes more than 30 seconds is served (#2022). After about a gigabyte of
  data was pushed to one repository, every new link of it answered 404 for good: its fetch was cut
  off after 30 seconds, landed nothing, and started over at each visit, and each try left its
  partial download on the disk, until a full disk would have stopped every repository's new links.
  A fetch may now take 15 minutes, or 5 when nothing has come by then, and goes on without its
  visitors, one such fetch at a time, so that the other repositories' go on beside it. What a cut
  fetch had downloaded is removed at its end, before the next one, and when the service starts. With
  less than 2 GiB free on the disk no fetch starts and no new share is taken, and the journal says
  so; the links the host has go on opening.
- A new link answers 503, with `Retry-After` and a sentence that says so, while the server is still
  fetching the repository, or can't just now, where it answered 404. A 404 now says that GitHub was
  asked, or that the server couldn't read its own copy. `workshop/files/README.md` says what to do
  about a full disk and about a repository too large to fetch.

**The bridge, on the participants' VMs and your own machines**

- `zab share` says that the file server is still fetching the repository, or can't just now, and to
  try again in a few minutes, when that is why it made no link (#2022): it said `HTTP 503` alone.
- `zab share --revoke` says that the file server can't tell yet whether the link still opens, and to
  open the link again in a few minutes, when the server answers an error or nothing (#2022): it said
  that the server still served the link.

## 0.2.29

What is new since 0.2.28, for a workshop's organizers first:
- **`!model opus` is Claude Opus 5.6 now,** in a topic with Claude. New topics start on the models
  and efforts they started on before.
- **A rollout's result begins with what is left to do:** each command to send, with when and why, or
  `Nothing is left to do.` The table under it needs no look any more.
- **An install that fails in a rollout leaves the VM its old release,** and a VM with too little
  free disk space is found before anything is changed there.

**Upgrade notes.** From 0.2.28, in this order: the server, then the VMs. An answer other than the one
given here is a reason to stop there.

- **The server, in-band, at any hour** (ADMIN §1.6; BOOTSTRAP §13.4, *Each release*). Review the
  published tag with 0.2.28's own `deploy.sh --review <commit> --since v0.2.28`, then send
  `!upgrade-server v0.2.29 sha256=<the review's SHA-256>` to the global admin bot.
  - **The plan** says `render_policy.py: unchanged since v0.2.28` (no IAM policy changes), `files
    host: unchanged since v0.2.28 (…)` and `privileged files changed: 2`: `pyproject.toml` and
    `uv.lock`, each by the version alone. No `admin.toml` key is new.
  - **After its `✅`,** once the bots are back, `!version` starts ``zab v0.2.29+…``. Its next line
    goes on naming the release that the files host has, `files host: zab v0.2.27+… · up to date`, and
    that is right: that host's code is the same in 0.2.27, 0.2.28 and 0.2.29, so this release has no
    `!upgrade-files`.
- **The VMs: `!rollout v0.2.29 all`** in each workshop, or `!rollout v0.2.29 every-workshop` to the
  global admin bot, **without `if-idle`, at an hour when few people work.** This release moves Codex,
  whose daemon restarts onto the new version, and `if-idle` never restarts it: with it, the release
  goes in on no VM that has 0.2.28's Codex, however idle (ORGANIZERS §3.5).
  - **What it ends:** each turn that runs on a VM when the rollout gets to it, Codex's and Claude's,
    where a message in the topic goes on from there; and, since the VM's Codex daemon restarts once,
    a command that Codex left running, unless it is a background job (`zab job`).
  - **It takes longer than 0.2.28's:** each VM fetches Codex 0.180.0 and Claude Code 2.1.358, some
    500 MB. On the test rig a VM took about 40 seconds with them, 20 without, and 8 go at a time. The
    row notes `agent CLIs: codex 0.177.3 → 0.180.0, claude 2.1.311 → 2.1.358`, and the older two stay
    on the VM beside them.
  - **Read the lines under the result's headline,** and send what they list, if anything. The server
    of this release writes them; 0.2.28's has only the table. A row listed for a download that failed
    has the release, with the older two: its command, sent once as it is, brings the new ones.
  - **A VM still on 0.2.27,** which 0.2.28's rollout skipped, gets 0.2.28's changes too.
  - **No row needs `restart-codex`:** the daemon restarts by itself, as its Codex moves. No default of
    the five settings changes, and each row keeps its own (#1147).
- **New topics start on the same models and efforts, and Codex's list of models is the same. Claude's
  short names mean newer models:** `opus` and `best` are Opus 5.6, `sonnet` is Sonnet 5.6, and
  `fable` is Fable 5.2. A topic set to one of them moves with it, at its next message.
- **No step of this release needs `!trust-fix`, and none needs a new image.** A VM from an older image
  gets this release's Codex and Claude Code at its first rollout, a spare at its adoption.
- **A `zab` on your own machine:** upgrade it while no turn runs there. `zab doctor` then warns where
  Codex isn't 0.180.0 or Claude Code isn't 2.1.358, a warning and not a failure.
- **Going back to 0.2.28.** A VM: `!rollout v0.2.28 <slug>`, without `if-idle`, which brings Codex
  0.177.3 and Claude Code 2.1.311 back, in less than a minute on the test rigs. It ends what runs
  there again: each turn, and a command that Codex left running. Topics go on, those begun on 0.2.29
  too. One set to a short name, such as `opus`, runs on the older model again; Opus 5.6 stays there
  by its full name, `claude-opus-5-6`. The server's way back is by hand (BOOTSTRAP §13.4).

**Changes since 0.2.28**

**The bridge, on the participants' VMs and your own machines**

- **After a sign-in to Claude with another account, a topic goes on** (#1939). The Claude Code of
  this release can stop at a conversation that began on another account, and each topic from before
  the `!login` would then fail at its next message. zab tells it to go on. The exception is an
  organization that keeps its conversations for a limited time: there such a topic can still fail,
  with Claude Code's reason, and a new topic goes on.
- **A failed `!login` to Claude goes on saying why** (#1939). This release's Claude Code words the
  reason in another way (`Couldn't log in: …`), and the bot reads both. Its sign-in link is shorter.
- **`!model opus` is Claude Opus 5.6 now** (#1939), with `!effort` from `low` to `max` as before. By
  its full name, `!model claude-opus-5-6`, it ran before too, on a Claude Code older than the one
  that Anthropic names for it. New topics start as they did, on `claude-fable-5-2` at `medium` with
  Claude and on `gpt-6.3-astra` at `high` with Codex, and a topic keeps the model and effort it has.
  - **Claude's short names mean newer models:** `opus` is Opus 5.6 (before, Opus 5.5), `sonnet` is
    Sonnet 5.6 (before, 5.5), `fable` is Fable 5.2 (before, 5.1), and `best` is Opus 5.6 too
    (before, Fable 5.1). A topic set to a short name runs on the newer model from its next message;
    one set to a full name stays on that model. On a Claude Enterprise plan, an admin of the plan
    turns Opus 5.6 and Sonnet 5.6 on, and until then `opus` stays Opus 5.5.
  - **Codex has no new model:** version 0.180.0 brings the same list as 0.177.3, with the same
    efforts.
  - **In a very long topic, Claude may summarize the conversation sooner,** near 400,000 tokens,
    where the model could hold a million.
  - **A question that Claude's safeguards take for an attack on widely used cryptography** can be
    answered by an older model: Fable 5.1 for Fable 5.2, Opus 5.5 for Opus 5.6. The turn's status
    then says so (below).
- **A spend limit of an organization's Codex gateway reads as a usage limit** (#1939; SPEC §8.5),
  as Codex's other spend limits do: the note says what to do, no longer `other` and the message
  alone.
- **When another model answers than the one you chose, the turn says so** (#1941; SPEC §4.9, §9.4).
  When Claude's safeguards flag a question, Claude Code, the program Claude runs in, can go on with
  an older model. The first line of the turn's status message then names that model after yours,
  with what the question was flagged as, if Claude Code says it. An answer to `!btw` ends with a
  note instead. The topic's next message asks for your model again. Two rare cases are left: if the
  bridge is restarted during that very turn, the topic goes on with the other model, until `!model`
  chooses yours again; and a `!btw` sent while that turn runs can go to the other model without a
  note. For Codex, the status names the other model, without a reason, when Codex reports that
  OpenAI's server answered with one.
- **Your cloud sessions stay out of Claude's reach in a topic** (#1943; SPEC §9.1). Others than you
  can ask your agent, so zab has kept your claude.ai connectors, such as Gmail or Drive, out of its
  turns. The Claude Code of this release also gives it a tool that reads your cloud sessions at
  claude.ai/code, and it already had one for your cloud scheduled tasks. zab now takes both out of
  a turn and of `!btw`, with its `/schedule`, so a topic can't make a scheduled task any more; in a
  terminal you can as before. From a topic Claude also can't start a sub-agent in the cloud, send
  a message to another session of yours there or on another machine, share an onboarding guide
  with your team, or save a plugin to your account or publish one to your organization. If Claude
  Code answers `/schedule` with a word about an override in your settings, that is zab's: there is
  nothing for you to remove. `claudeai_connectors = true` in the bridge's config, off by default,
  brings all of this back but the plugins, which need your yes in a terminal.

**Workshop scripts and the admin bot**

- **A rollout checks a VM's free space before it changes anything** (#1934). A row with too little
  fails at the first read on the VM: `disk: 412 MB free, and this rollout needs 1000 MB: nothing
  was changed on this VM`. Its bridge isn't touched, and a note says what to do: `!grow-disk`, or
  free some space, then the command to send again. A rollout needs 100 MB for the release, or
  1000 MB where it also brings Codex or Claude Code to the release's version. With `if-idle`, a VM
  in use with too little space fails too, and is no longer skipped. Before, such a row could fail
  halfway, at the install or at the agents' programs.
- **An install that fails in a rollout leaves the VM its old release** (#1934). `uv tool install
  --force` removes the old release first. It can then stop, with `Directory not empty` when a `zab`
  starts meanwhile, such as the admin server's status read or the sentinel, or on a full disk. That
  left neither release in place: the bridge couldn't start, and the row said only uv's progress,
  such as `Resolved 9 packages in 111ms`. The old release is now set aside before the install and
  put back if uv fails, whatever the cause, and the install is tried once more. The row quotes uv's
  own error with its causes, and says what the VM runs now and which command to send. `trust_fix.py`
  quotes uv's errors in the same way. What the admin scripts quote is now redacted by the bots'
  rules for an HTTP credential, a private key without its end, and a Zulip key after a user or a
  name. ORGANIZERS §3.5 says what to do with such a row.
- **A rollout says what is left to do** (#1938). Its result begins with how many rows the release
  went in on, then each command to send, once for all the rows that need it, with when to send it
  and each row's reason: a row that failed, was skipped, was updated with something undone, or whose
  result can't be read. With none, it says `Nothing is left to do.` The last message of a rollout of
  every workshop has this for all of them, so it is all that must be read; a rollout cut short names
  the rows it left. `status.py`'s JSON no longer takes the table's place in the message, and each
  workshop's part attaches its output under its own name, `P-<n>-<workshop>-apply.txt`.
- **A rollout brings each VM to Claude Code 2.1.358 and Codex 0.180.0** (#1939; SPEC §8.3), from
  2.1.311 and 0.177.3: Anthropic names 2.1.354 or later for Opus 5.6. The row notes `agent CLIs:
  codex 0.177.3 → 0.180.0, claude 2.1.311 → 2.1.358`, and keeps both older versions on the VM. The
  Codex daemon restarts onto the new version, which ends a Codex turn running then, and a command
  that Codex left running. A new image gets both by default, and no new image is needed for them.

**Images**

- **An image build from the public repository finds its packages by itself** (#1326): Macaulay2's
  and PARI's are releases there too, `deps/macaulay2-1.26.06+ds-5` and `deps/pari-data-20261107`,
  so `--deps-release` and `--pari-data-release` are only for another repository's copy.
- **The image build's smoke tests ask for the Lean server from the agent's home** (#1939;
  `workshop/ami/README.md`). In `/`, where `build.sh` and `build_ami.py` asked before, Claude Code
  2.1.358 doesn't start it, so a build with this release's versions failed there. What the image
  holds is as it was.

**Tests and CI**

- **The contract tests take Codex 0.180.0's schema** (#1939; SPEC §8.3, §15.2):
  `docs/protocol/codex-0.180.0/`, Codex's own committed schema at `rust-v0.180.0`. The fake Claude
  prints a sign-in as 2.1.358 does, and can stop at another account's session.

## 0.2.28

What is new since 0.2.27, for a workshop's organizers first:
- **After an update or a wake, the first answer comes sooner:** a message no longer waits until all
  the VM's other topics have reopened.
- **A short restart of the bots no longer ends a command that Codex left running,** and an answer
  that Codex gives meanwhile is posted. This release's own rollout still ends such commands, once
  more.
- **Claude keeps a topic's conversation for ten years after its last use** on a workshop's VM, no
  longer 30 days. Where one is gone already, the topic says so.
- **`!stop` can be sent again** where the first one wasn't confirmed. With Codex, a command that
  runs at a `!stop` goes on, as before, and Codex now looks for it in its next turn.
- **A VM no longer stays up,** and out of `if-idle` rollouts, over a Codex turn that ended long ago.

**Upgrade notes.** From 0.2.27, in this order: the server, then the VMs. Read each answer whole, in
its attachment where the message is cut. An answer other than the one given here is a reason to stop
there.

- **The server, in-band, at any hour** (ADMIN §1.6; BOOTSTRAP §13.4, *Each release*). Review the
  published tag with 0.2.27's own `deploy.sh --review <commit> --since v0.2.27`, then send
  `!upgrade-server v0.2.28 sha256=<the review's SHA-256>` to the global admin bot.
  - **The plan** says `render_policy.py: unchanged since v0.2.27` (no IAM policy changes), `files
    host: unchanged since v0.2.27 (…)` and `privileged files changed: 2`: `pyproject.toml` and
    `uv.lock`, each by the version alone. No `admin.toml` key is new.
  - **After its `✅`,** once the bots are back, `!version` starts ``zab v0.2.28+…``. Its next line
    goes on naming the release before, `files host: zab v0.2.27+… · up to date`, and that is right:
    the files host's code is the same in both, so this release has no `!upgrade-files`.
- **Before the VMs, ask the participants of a workshop in use** whether Codex is running a command
  that they want to keep, one that went on after its turn ended. The rollout ends it, once more
  (#1794), unless it is a background job (`zab job`). `!status` doesn't show such a command, and
  `if-idle` skips its VM only where it keeps the VM's load at 0.5 or more.
- **The VMs: `!rollout v0.2.28 all if-idle`** in each workshop, which leaves out the VMs that
  somebody is using (ORGANIZERS §3.5). It ends `✅` with rows skipped or without.
  - **A row that it skipped** gets the same some hours later, by its name. Where the reason ends
    `use !rollout without if-idle`, or the row was skipped twice, send it without `if-idle`, while
    neither agent has a turn running there.
  - **A topic whose Codex turn runs over the rollout all the same** (#1794) shows "Error" on that
    turn's status, holds its messages, and says that it needs recovery; the turn itself goes on.
    Send `!status` there once the turn has ended: that posts its answer, and then what was held
    runs. `!stop` doesn't reach the turn meanwhile. If another turn has ended in the same Codex
    thread before that `!status`, such as one of a terminal's, the answer stays in Codex's thread
    alone.
  - **A topic whose Codex session a terminal has open at that moment,** even with no turn running,
    says that it needs recovery, and holds its messages (#1794). Quit that terminal's Codex, wait a
    minute, then send `!status` there.
  - **A row's note `claude transcripts: kept 3650 days from now on (cleanupPeriodDays was unset)`**
    is as it should be, the first time (#1811). After `claude transcripts: FAILED: …` the VM has the
    release without that setting: send the row's rollout again. If it fails again,
    `workshop/admin/README.md` §2, step 2, says what the reasons mean.
  - **No row needs `restart-codex`:** the agent CLIs' pins are 0.2.27's (Codex 0.177.3, Claude Code
    2.1.311), and the Codex daemon's unit doesn't change. No default of the five settings changes
    either, and each row keeps its own (#1147).
- **No step of this release needs `!trust-fix`,** for a new workshop or an old one, and none needs a
  new image: a VM that the upgraded server launches gets the ten years at its first boot. 0.2.27's
  `!trust-fix all`, where it hasn't been sent, still can be, on any day (#1413).
- **A `zab` on your own machine:** upgrade it while no Codex turn runs there and no terminal has a
  topic's Codex session open. Claude Code still deletes a conversation there 30 days after its last
  use, unless `cleanupPeriodDays` in your `~/.claude/settings.json` says otherwise (SPEC §9.2).
- **Going back to 0.2.27.** A VM: `!rollout v0.2.27 <slug>`, which again ends what Codex left
  running there; the ten years stay set, and a VM that comes forward again is as at its first
  upgrade. The server's way back is by hand (BOOTSTRAP §13.4).

**Changes since 0.2.27**

**The bridge, on the participants' VMs and your own machines**

- **After a start of the bridge, a message no longer waits until all the VM's other sessions have
  reopened** (#1788). The bridge reopens every session it has, one at a time, and the session a
  message had come for could take its turn last, so that the first answer came later the more topics
  the VM had: some 20 s for Claude on our test VM, which has 2,500 sessions, and 32 s for Codex.
  - **The sessions with something to do go first:** a message or a command that waits, a turn that
    the stop cut, a `!fork`, a `!btw`; and so does one that something comes for while the others are
    still being reopened. Such a session waits for at most one that has nothing to do. The same
    holds when Codex's daemon reconnects. This counts most after a restart of the bridge alone,
    where Codex still holds the topics used since the VM's start: reopening an idle one of them took
    2 s on our test VM.
  - **A reopening that changes nothing writes nothing.** Each rewrote the session's row in the
    store, nearly always with what it held already, and waited for the disk. Now a row that holds
    the values already isn't written, by a reopening or by any other update. A row that differs is,
    by what the store holds and not by what the bridge remembers, so one whose earlier write failed,
    on a full disk for one, is still put right.
- **What a Codex topic left running now outlives a restart of the bridge** (#1794). A command that
  Codex had started and left running, such as a long computation, ended some seconds after each
  start of the bridge, after an upgrade too, though Codex itself had not been restarted: to take
  up the topic again, the bridge made Codex load it anew. It now takes up a topic just as it is, if
  Codex still has it as the bridge had loaded it. That also saves 2 s for each such topic, which
  the first message after a restart had to wait for.
  - **Once more, at this upgrade,** such a command still ends: the release before didn't mark the
    topics it loaded. The upgrade notes above say what to ask first, and what a Codex turn does
    that runs over the upgrade.
  - **Later,** one still ends where the bridge is away for more than a minute, as a rollout may
    keep it, and at a restart of Codex: `zab job` remains the way to run what must go on.
  - **What the bridge tells Codex about itself, and an edited `config.toml` of Codex's,** reach
    such a topic when Codex next loads it: after `!restart codex`, or a stop of the VM. The agent
    gets the bridge's own instructions with its next message, as before.
  - A topic that a terminal opened while the bridge was away, and has left again, is loaded anew as
    before, so that Codex works there under the topic's own name, and a command left running there
    ends.
- **Codex no longer works in a topic under the name of a terminal that has it open** (#1794). If a
  terminal had opened a topic's Codex session while the bridge was away, and still had it open, the
  bridge used it, and commits there were made as whoever the terminal's user is. The topic now says
  that it needs recovery, and `!status` there says that the commit identity is unverified, with what
  to do: quit the terminal's Codex, wait a minute, then `!status` again.
- **`/mcp` in a terminal's Codex may list a server named `zab-load-` and 16 characters** (#1794). It
  is disabled, and never starts: it is how the bridge recognizes the topics it loaded.
- **A message no longer shows "needs recovery" for a moment while Codex restarts** (#1794). When the
  connection to Codex ended just as the bridge was taking up a topic again, the topic counted as
  failed until the bridge had connected again, some seconds later, and answered then.
- **An answer that Codex gives while the bridge restarts is no longer lost** (#1799). When a turn's
  answer came while the bridge was away, and the turn ended just after the bridge was back, the
  topic could show "(no final message)". After a lost connection to Codex it could show an earlier,
  interim message as the answer. The answer is now posted.
  - Not for a turn that was stopped or failed: if its last message came while the bridge was away,
    the topic still shows "(no final message)", or the last message before. Ask Codex for it.
  - If Codex wrote on after its answer, as after a message sent while it worked, and the bridge
    was back for that interim message alone, the topic shows the interim message.
  - A topic that needs a `!status` after a restart no longer looks idle once a turn there has ended,
    a terminal's too, with its next message waiting for no reason given.
- **`!stop` no longer stops a terminal's turn while an answer waits for its delivery** (#1801). If
  Zulip refused a Codex turn's answer, and a terminal then ran a turn in the same session, a
  `!stop` in the topic, or a 🛑 on the ended turn's status, stopped the terminal's turn. A `!stop`
  is now answered as with no turn running, and says that the answer waits, and that `!status`
  sends it. The 🛑 does nothing.
- **A VM no longer stays up, and out of `if-idle` rollouts, over a Codex turn that ended long ago**
  (#1802). When somebody sent `!detach` in a topic while Codex worked there, and the bridge then
  restarted and couldn't take the turn up again, as while Codex was overloaded, the turn counted as
  running until the bridge next connected to Codex, often at its next start. Meanwhile idle stop
  never stopped the VM, each `!rollout` with `if-idle` skipped it ("1 turn(s) running"),
  `!final-sync` didn't commit that folder's work, and later turns in the folder said that their
  changes may include work of a bot that wasn't working. The bridge now asks Codex about such a turn
  every ten minutes, without opening its session, and records how it ended.
  - The turn's status is the one that it ended with, also where the session went on in another
    topic, by `!attach`, before the bridge had asked: a turn that had completed was recorded as
    interrupted then.
  - A turn that still runs keeps the VM up, as before. Nothing is posted in the detached topic.
- **A second `!stop` works when the first one wasn't confirmed** (#1805). After "No stop
  confirmation after 30 seconds.", another `!stop` did nothing, though the turn could still
  run: Claude's bot said that no turn was running, and Codex's that one started outside Zulip was.
  It now asks the agent again to stop that turn, and says so, as a 🛑 on the turn's status does.
  If the turn has ended meanwhile, its answer is posted. A turn that you started in a terminal is
  left alone.
- **A Claude topic whose conversation is gone says so** (#1811). By default Claude Code deletes its
  record of a conversation after 30 days without use. The topic's next turn then started afresh,
  and nobody told Claude or the participant. Now a line in that turn's status message says it,
  once, and Claude is told that `zab history` has the topic's messages. `!btw` and `!fork` in such
  a topic now say that Claude has no completed turn on record there, no longer that there is none.

**Workshop scripts and the admin bot**

- **A topic with Claude keeps its conversation for ten years after its last use** (#1811), not 30
  days, on a workshop's VM. At 30 days, Claude Code's default, it was deleted, and a topic resumed
  later started afresh. The image and the first boot set the ten years on new VMs, and `!rollout`
  sets them on the VMs that run already: the first time, their rows note
  `claude transcripts: kept 3650 days from now on (cleanupPeriodDays was unset)`.
  - A conversation deleted before that rollout can't be brought back. The topic's messages are still
    in Zulip, where the agent can read them.
  - Not for a participant whose Claude account belongs to an organization that sends Claude Code
    settings of its own: these replace the VM's.

**Images**

- **An image build no longer needs PARI's own site for PARI/GP's source** (#1789;
  `workshop/ami/README.md`). Where `pari.math.u-bordeaux.fr` gives no copy with the SHA-256
  `build.sh` records, step 3 takes the release's tarball from Debian's archive, held to the same
  SHA-256; on Dec 24 a check build stopped there after about 26 minutes of connection attempts.
  For every pinned download of `build.sh`, a connection attempt now ends after 20 seconds, so that
  a URL on a host that doesn't answer costs about 3 minutes, and a URL that serves another file is
  named with that file's SHA-256 and the next one is tried, where the build stopped before.

**Docs**

- **With Codex, a command that runs when you send `!stop` goes on** (#1808), also the one that the
  agent was waiting for: ask the agent to stop it. The participants' guide said so only of a
  command in the background. The agents' own instructions now tell Codex to look for such a
  command in its next turn, to stop it unless you want it to go on, and to say so. The
  organizers' guide names it among what keeps a VM up overnight.

## 0.2.27

What is new since 0.2.26, for a workshop's organizers first:
- **A failed turn says what happened** and what to do next, in a sentence, and a stopped VM still
  wakes after an outage of a few minutes or a restart of the waker.
- **A link in an answer** opens for 30 days, and one made after the VM's update no longer shows the
  whole repository. An agent can revoke it, or make a share link that ends by itself.
- **Fewer rows by hand:** `!roster add` makes the row of one person whom `!roster sync` left out,
  and `!roster retag` puts a VM's tags right. `!status` names what is out of step, and what to send.
- **`!rollout … if-idle`,** from the next release on, updates only the VMs that nobody is using.
- **New images** have Lean v4.36.0 with its Mathlib. VMs that already run keep theirs.

**Upgrade notes.** From 0.2.26, in this order: the checks before it, the server, the files host,
then the VMs. Read each answer whole, in its attachment where the message is cut. An answer other
than the one given here is a reason to stop there.

- **Before it,** while the server runs 0.2.26. Where `!protect` or `!provision` below finds a row,
  the bot refuses the plan, `❌ P-<n> refused: the dry run failed: …; nothing was done`, with the
  row's line under it, and there is nothing to `!reject`.
  - **No row is named `if-idle`** (ORGANIZERS §3.1), a word this release reserves: the bots don't
    load the roster of a workshop that has such a row. `!roster show if-idle` to each workshop's bot
    answers ``❌ expected a slug of this workshop's roster, got `if-idle`: …``. A row shown: rename
    it with `!roster rename`, which works only before anything is made for the row; if that is
    refused, don't upgrade yet.
  - **The server's roster names each spare that a deployer gave a row by hand** (ORGANIZERS §7 and
    §7.2, *A broken VM*). Where only the deployer's copy does, stop until the server's does too: a
    rebind, `!waker on` and a rollout would act on the row's old VM, and can end `✅` there, while
    the VM in use goes on admitting whom it did.
  - **Each VM's `participant` tag names its row** (#1407). From this release on the waker starts a
    VM only for the row whose slug its tag has, in any case, or for the row that names a spare.
    `!protect on all` in each workshop with a VM, only to read its plan: a line for each row,
    `<slug> i-… (…): …`, then `dry run: nothing changed`. Then `!reject` it.
    `<slug>: no live instance with workshop=…` names a row whose VM has another tag, or has ended.
    Right after the server's upgrade, `!roster retag <slug>` corrects the tag, where the row's
    `host` names the one that the VM has. Where it doesn't, settle the row before the upgrade (ADMIN
    §3.3, *A deployer's fix of a refused row*). A spare given by hand keeps its tag.
  - **Whoever holds a bound row's e-mail loses access** (#1459): from this release on, a row's bots
    and waker obey its Zulip ID alone. `!provision zulip all` in each workshop, only to read its
    plan, then `!reject` it. `binding changed: refused (… now matches user <id>)` names a row whose
    address another Zulip account has. Ask the participant whether that account is theirs and, if
    it is, which of the two they will use here (ORGANIZERS §3.3). Only if that is the other account,
    rebind the row first (ADMIN §2.5, *A rebind by hand*). Otherwise, or if they can't be asked,
    note the row, which is closed right after the server's upgrade (below). Where the line ends
    `now matches no single user); …`, no account shows the row's address: go on.
  - **A waker config edited by hand names each bot `codex-<slug>` or `claude-<slug>`** (#1407), or
    the waker refuses the file and wakes nobody. On the server,
    `sudo grep -n '^name' /var/lib/zab-admin/waker/config.toml` prints those names and the
    workshops', and no others. `push_waker.py` writes no other.
  - **The maintainer's two checks before signing are by hand once more** (#1177, #1179), since
    0.2.26's `upgrade.py` has neither. The public clone fetches from and pushes to the public
    repository's HTTPS address alone: `git -C ~/zab-public/repo remote get-url --all origin`, and
    the same with `--push`, each print `https://github.com/MathAgents/zulip-agent-bridge.git` and
    nothing else. And the Python 3.12 that uv gives the export's suite makes a venv with pip, for
    which Ubuntu 24.04's own needs `sudo apt install python3-venv`.
- **The server, in-band** (ADMIN §1.6; BOOTSTRAP §13.4, *Each release*). Review the published tag
  with 0.2.26's own `deploy.sh --review <commit> --since v0.2.26`, then send
  `!upgrade-server v0.2.27 sha256=<the review's SHA-256>` to the global admin bot. (The maintainer
  publishes the release with 0.2.26's `upgrade.py --publish`, #991.)
  - **When:** not from 05:45 to 07:30 of the server's clock (UTC on Ubuntu's EC2 images), nor in the
    first 90 minutes after its boot. The server gets its needrestart drop-in only from this upgrade,
    so Ubuntu's daily upgrade could restart its units in the middle of the apply (#1186; ADMIN
    §1.9).
  - **The plan** says `privileged files changed: 18`, `render_policy.py: unchanged since v0.2.26`
    (no IAM policy changes) and `files host: its code changes since v0.2.26`. No `admin.toml` key is
    new. The release paths are 69, two more than 0.2.26's: `workshop/admin/check_keys.py` and
    `workshop/admin/regenerate_bots.py`.
  - **After its `✅`,** once the bots are back, `!version` starts ``zab v0.2.27+…`` and its next line
    ends `· differs`, until the files host's update. Six minutes later, a `!status` line
    ``⚠ <slug>'s waker …: send `!waker on <slug>`.`` names what to send (#1407).
  - **Then, before the files host, close each row noted for its e-mail** (#1459). Its VM still obeys
    the other account, until a rollout by the upgraded server. To the row's workshop's bot:
    `!waker on <slug>`, only where the row's waker is on; then, even if that failed,
    `!rollout v0.2.26 <slug>`, without `if-idle`. It interrupts the row's running turns, and only
    its `✅` ends that account's access to the VM. ORGANIZERS §3.3, *A row's Zulip ID onto its VM and
    its waker*, says how to see whether the waker is on, and what to send if `!waker on` fails. A
    row without a VM needs neither.
- **The files host: `!upgrade-files v0.2.27`** to the global admin bot (ADMIN §1.6), before the VMs,
  since `zab share --days` needs it (#1595). After its `✅`, `!version`'s second line reads
  `files host: zab v0.2.27+… · up to date`.
  - **When:** as for the server, by the host's own clock and boot. A files host bootstrapped before
    this release has no needrestart drop-in, and this update brings none
    (`workshop/files/README.md`, *Library updates*).
  - **From then on every answer's link older than 30 days stops opening,** those posted before the
    update included.
  - **A repository whose record of revocations can't be read is refused,** each of its links with a
    503 (#1606). On the host, `sudo journalctl -u zab-files --since -1h -o cat | grep 'record
    unreadable'` prints nothing, or names it.
  - **A revocation by hand that said `revoked` only on a second try,** before this release, may not
    have held (#1608). Open its link in a private window: a 404 says that it holds. If the link
    opens, run the `unshare` again, which finds a share only once its link was opened, and check
    that the link answers 404.
- **The VMs: a plain `!rollout v0.2.27 all`** in each workshop, at a break, since it interrupts
  running turns. Its result is `✅`, and `!status all` then reads `0.2.27` under `zab` for each
  running row. Until then the VMs run 0.2.26, wake and answer, but for a row that the checks before
  the upgrade name.
  - **Not `if-idle`:** it skips every VM before this release, `skipped: no admission gate (zab <
    0.2.27): use !rollout without if-idle`.
  - **No row needs `restart-codex`:** the agent CLIs' pins are 0.2.26's (Codex 0.177.3, Claude Code
    2.1.311), and the Codex daemon's unit doesn't change. No default of the five settings changes
    either, and each row keeps its own (#1147).
  - **`all` is now the rows with a VM** (#1559), so the count in the phrase `rollout <n>` may be
    smaller than before. A rollout that refreshes the waker's keys of at least one row restarts the
    waker once, and a row that its output names `not refreshed: …` needs `!waker on <slug>`, once
    any fault named there is put right (#1489).
  - **A row launched again before the upgrade keeps its earlier VM's settings** (#1559):
    `!status <slug>` shows them, and a setting named in the row's rollout changes it.
- **No step of this release needs `!trust-fix`,** for a new workshop or an old one: a rollout puts
  the pinned agent CLIs on each VM without it. `!trust-fix all`, on any later day, also turns off
  Claude Code's own updates on the VMs that already run (#1413), which a rollout doesn't do. New
  images have that setting. Its result is `✅`, with `ok` under `check` for each row.
- **A `zab` on your own machine that sets `approval` for Codex** (#1520): write
  `approval = "never"`, or take the setting out, before you upgrade it. Codex can no longer be set
  to ask through Zulip.
- **`lean-project` on a VM that already runs** changes only by a rollout with `lean-shared`. Then
  `lean-project --repair DIR` puts right a project whose name had a hyphen (#1676).
- **A fleet wheel that the server has no record of placing is refused** (#1462). Up to 0.2.26,
  `deploy.sh` placed a wheel before it recorded it, and a run cut between the two left one that no
  record names; a deploy of an earlier release still can. The block below these notes, run on the
  server once it runs this release, lists such wheels, and changes nothing.
  - `exit 0` alone: each wheel is checked against its record.
  - A release's own name, `zulip_agent_bridge-X.Y.Z-py3-none-any.whl` with its numbers and nothing
    else: `!rollout` refuses that wheel with the one command that places it again (BOOTSTRAP §11).
  - A name that ends in `.whl.new` is a copy that a cut run staged: leave it. Never paste any other
    name that the list prints into a shell.
  - A traceback that ends in `PermissionError`: the bots can't read the record, and
    `sudo chmod 0644 /opt/zab-admin/deploys.jsonl` puts that right.
- **Going back to 0.2.26.** The server's way back is by hand (BOOTSTRAP §13.4): its waker and its
  pushes then admit a bound row's e-mail beside its ID again. A files host that goes back opens
  again the answers' links that have ended or that were revoked there, and serves shares made for a
  time until they are revoked: first revoke each line of `server.py shares` that shows `, ends `
  (`workshop/files/README.md`, *Rollback*). A VM that goes back and later comes forward again may
  post the answer of a stopped turn a second time (#1442).

The list of fleet wheels that no record names (#1462):

```sh
sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -c 'import hashlib, os, stat, sys
from zab.admin import kept
d = sys.argv[1]
kept.recorded_sha256("")  # the record read whole first: an error stops it before any name
for n in sorted(os.listdir(d)):
    p, sha = os.path.join(d, n), None
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                with open(fd, "rb", closefd=False) as f:
                    sha = hashlib.file_digest(f, "sha256").hexdigest()
        finally:
            os.close(fd)
    except OSError:
        pass
    if sha is None or kept.recorded_sha256(n) != sha:
        print(ascii(n))
' /var/lib/zab-admin/releases/wheels; echo "exit $?"
# exit 0
```

**Changes since 0.2.26**

**The admin server**

- **`!adopt-spare` refuses a wheel whose `zab/config.py` it can't read** (#1166; ADMIN §3,
  action 6). An empty or cut wheel, a file that isn't a zip, or a wheel without
  `zab/config.py` passed adoption's check, which then went by the release's version, so the
  plan was approved and push_config refused the wheel only after the spare had been
  retagged and its bots and waker set up; `!status` meanwhile said what the spare would get.
  The plan is now refused first, in push_config's words, `cannot read zab/config.py of the
  wheel …: move it aside, …, then run deploy.sh --wheel again`, and `!status` says so. Where
  adoption's check fails itself, `!status` now says `**A spare gets** the workshop's: …; the
  others not known: the bot couldn't check !adopt-spare.`, never "its release's default",
  which a 0.2.24 server's adoption doesn't write. A plan's `Set back before 0.2.24` entry
  credits the plan whose record gave a row the value, `(recorded for this row by P-2; P-3
  recorded the default)`, which an adoption may have replayed from the rollout that named
  it: it said `named by P-2`.
- **The grammar's refusals never quote a word that could be a key** (#1158; ADMIN §2.2,
  ORGANIZERS §2.1). A word in a command's free positions that the verb doesn't take came back
  quoted in the bot's refusal, `` `ZHVtbXkx` is not an argument of !upgrade-files ``, whenever
  it was made of the characters a key or token in base64 or hex is made of. So a credential
  pasted by mistake was posted again under the bot's name. Such a word is now named by its
  kind, then the verb's usage: `one word is not an argument of !upgrade-files (!upgrade-files
  VERSION)`, and `one slug names no row of this workshop's roster (…)`, whose hint still names
  the workshop whose roster has that row. A refusal quotes only a keyword, a setting's `key=`
  without its value, a row or a `zab-spare-N`. A fixed argument that doesn't parse, where a
  pasted key was quoted as well (`expected a release tag this server takes, got `…``), is
  quoted only in a shape no key, code or card number has (a date or a time, a version, a plan
  ID or a disk size, never bare digits), and an unknown command never. `!show-workshop`,
  `!set-workshop` and `!new-workshop … like=` don't name a workshop the server lacks either,
  whose name could be a lowercase key. A command the grammar takes goes on to its plan, whose
  dry run may still name an argument it can't find, as `!new-workshop`'s names a user ID that
  isn't a user.
- **The config helper keeps `admin.toml`'s line ends** (#1156; ADMIN §2.10). `!new-workshop`,
  `!set-workshop` and `!set-server` wrote an `admin.toml` saved with CRLF line ends back with
  LF ones, a change the plan's diff didn't show, and the `before_sha256` of `changes.jsonl`'s
  record, and so of the audit chain's `config` record, was not the SHA-256 of the
  `admin.toml.bak` kept beside it. The helper now writes the file back with the line ends it
  had, and the record's digests are of the two files' bytes. A file that mixes CRLF and LF line
  ends, or has a CR alone, is refused, and nothing changes. `zab-admin-config.path` names
  `!set-server` too. BOOTSTRAP §13.4 step 3's hand install of `admin.toml` checks with `cmp`,
  just before the install, that the server's file is still the one copied, which narrows the
  window in which it could undo a change the bots applied since.
- **Inline output is cut at a line's end, and `!roster show` attaches the whole roster**
  (#1081; ADMIN §2.7, ORGANIZERS §3.1). The bots' fenced blocks of a file's or a script's text,
  a refused or unchanged plan's output, `!audit`, `!roster show` and `!show-workshop`, were cut
  at 4000 characters wherever that fell, so the last line shown could stop inside a word. A
  block now ends with the last whole line that fits, and a line too long to fit even alone is
  left out whole, with `[a line of 5,210 characters: in the attachment]` in its place.
  `!roster show` attached nothing when its table was cut, so a long roster showed its first rows and
  no way to read the rest at once. It now attaches the whole table, as `roster.txt`, and so do
  `!roster show <slug>`, `!audit` and `!show-workshop` when their block is cut. Of a table over 1 MB
  the attachment holds the first part, and its note says so (#1270). The table
  starts with `slug`, `excluded` and `zulip`, the columns checked before a launch, where a
  phone shows them.
- **`zulip_provision.py` reads a recorded user that the bulk `GET /users` leaves out** (#1093;
  ORGANIZERS §4.1). Zulip's bulk user listing can leave out a user who exists and is active.
  `!roster sync` reads such a subscriber on its own, and so linked a late joiner's row by their
  Zulip ID, but the provisioner's `--no-rebind`, which links a synced row by that ID, looked
  for it in the bulk listing alone. So it refused the row, `binding changed: refused
  (zulip_user_id … kept; the roster e-mail now matches no single user)`, and a late joiner's
  `!adopt-spare` stopped at its third step. It now reads each recorded ID the listing lacks
  from `GET /users/<id>`, one request a row, said on one line with no address (`user <id>:
  not in GET /users; read from GET /users/<id>`), and links an active human by it. A bot, a
  deactivated user or no such user is refused as before, and any other failure of that read
  (a 5xx, a rate limit) stops the run. `provision_repos.py`, which looks a recorded ID's GitHub
  field up in the same listing, reads it the same way, for every row of the roster, so that
  an unlisted row's claim to a login still counts under `--only`, and no longer reports
  `Zulip user … not found` for such a row. So does the provisioner under `--no-rebind --only`, which
  then refuses a row whose e-mail is now another row's user, as a whole run does (#1218).
- **The waker step prints a line per VM, and no address** (#1088; ORGANIZERS §3.5, ADMIN
  §2.4). `push_waker.py --config-dir`, the waker step of `!waker on`, `!waker off`,
  `!adopt-spare` and each row of a `!retire`, printed the workshop's whole waker entry, every
  remaining row's two bots with their allowlists' e-mail addresses, to report one row: about
  350 lines a step, repeated for each row of a batch, and kept in the audit's stored output.
  It now prints a line for each VM it opts in or out (its instance ID, its bots, and how many
  Zulip user IDs and e-mail addresses its allowlist holds), then the workshop's totals after
  it, `harvard-2026's waker after it: 12 VMs, 24 bots`. The warning for a row with no bot
  there stays. A deployer's `--show-entry` prints the whole entry as before.
- **needrestart no longer restarts the zab units; the bots take library updates up at a quiet
  moment** (#1186; ADMIN §1.9). Ubuntu 24.04's unattended-upgrades runs needrestart after each
  upgrade, and needrestart restarted every service that maps a replaced library at once. On
  Dec 4 that restarted the bot in the middle of an apply, whose plan ended interrupted.
  - `deploy.sh` installs `/etc/needrestart/conf.d/zab.conf` at every deploy. It sets
    `override_rc` to 0 for `^zab-.+\.service$`, so needrestart restarts no zab unit itself.
    Every other service is restarted as before.
  - Every 30 minutes the bot compares, with no privilege, the end of apt's newest run that upgraded
    or removed a package (`/var/log/apt/history.log`) with the starts of the long-running zab units
    (`systemctl show`). When one started before it, the first quiet moment holds a round, at most
    once a day, never while unattended-upgrades runs, or while `systemctl` can't say whether it does
    (#1226). Quiet means no command from its arrival until its answer is posted, no plan being
    planned, approved or applying, no month-end DM under way, and no disk growing.
  - The round holds every workshop (an approval is answered `busy:`). It rewrites
    `/var/lib/zab-admin/restart-request`, which starts a new root oneshot,
    `zab-admin-restart.service`, of one fixed command: `systemctl try-restart` of the collector,
    the console, the waker and the starter's service. It writes a `lib_restart` audit record of
    which restarted, read back by their `InvocationID`. When the bot started before the upgrade,
    the bots then restart themselves.
  - The drop-in applies only while the running release has `src/zab/admin/librestart.py`: after
    a downgrade to an earlier release, needrestart restarts the zab units again, with no step by
    hand. The path unit and its oneshot carry the same condition.
- **A missing waker config alerts, where it read as every workshop opted out** (#1178; ADMIN
  §1.8, ORGANIZERS §4.1). The waker monitor read a missing config as "no opt-ins", so a config
  lost in an upgrade, say, would have stopped every wake with no `⚠ waker down` line and no
  alert. The server's record now keeps each row's last successful `!waker`, of any selection,
  and an `!adopt-spare`'s row while the fleet's waker is on, until a `!teardown` or `!retire`
  may remove its VM. A workshop with rows on there, whose config, missing or not, names none of
  those rows, gets one `⚠ **waker config missing:** …` post in its `alerts_channel` (topic
  `waker`), once two checks in a row find it so, and `⚠ waker config missing: …` at the end of
  `!status`. `✅ waker back` follows once the config names a row again and the waker says it
  serves the workshop. A config that can't be read gives no alert, as before, but in a workshop
  with rows on, `!status` now ends with `⚠ waker config unreadable: …`. While a missing config
  stands, a waker down for the rows the config still names is said too (#1200): `!status` gives
  both lines, and the bot posts `⚠ **waker down since …** for the rows of <ws> its config still
  names` as a second alert, or in the same one when both come at once; a config restored while
  the waker is still down gets `⚠ **waker config:** it now names …`, which says how many of the rows
  with the waker on it names, and which it still doesn't (#1223), and a back for the rows still
  named waits for the waker's own word.
- **`deploy.sh`'s review shows a code point above U+10FFFF as `!upgrade-server`'s plan does**
  (#975; ADMIN §1.6). Perl's lax `utf8::decode` takes such a code point (`F4 90 80 80` is
  U+110000, up to perl's own 7- and 13-byte forms), and `sanitize` wrote it back raw, in perl's
  encoding, where the plan helper, which decodes strictly, showed the line's bytes as `<XX>`.
  Now `sanitize` takes such a line as not UTF-8 too, and both show each of its bytes above 0x7F
  as `<XX>`. The deployer reviews with the running release's `deploy.sh`, so the deployer's
  `.review` and the plan's review agree on such a line from the upgrade *from* this release on;
  the upgrade to this release is still reviewed with 0.2.26's `deploy.sh`. A10b's review now
  holds such a line. `deploy.sh` is privileged; of the plan helper, only a docstring changes.
- **The server's GitHub token's expiry, said ahead** (#1238; ADMIN §5). The bot reads the
  expiry GitHub gives for the token, in the header of a `GET /rate_limit` sent with it. It reads
  it every hour, and the server's bot posts in its channel, `#zab-admins`, 30 days before and 7
  days before, each once, a restart included. `!version` on the server's bot says it:
  `GitHub token: expires 2027-05-31 00:00 UTC, in 177 days`, or why there is none (a 401 for a
  token expired or revoked). Kept VMs need the token through their last month: an expired
  invitation is sent again with it, and a kept row's end checks with it that the repository
  still exists. Nothing tracked its expiry before.
- **The console keeps up with 500 VMs** (#918; ADMIN §4.1). It read every VM's termination
  protection in one pass, every ten minutes, a call each: for 500 VMs, at 0.1 s a call, 50 s of the
  minute that a pass has. Each pass now reads about a tenth of them. No VM's is older than it could
  be before. Only the first pass after a start still reads them all.
- **The starter answers for up to 1,000 VMs in a workshop** (#918; ADMIN §11.1). With a 501st, it
  refused the waker's question about all of them, so nobody's message woke a VM in that workshop.
- **Many wakes at once start their VMs sooner** (#918; SPEC §13.4.1). The starter let the waker
  read EC2 10 times at once and then once a second, which the wakes of ten workshops at once used
  up. Now it is 20 times and then 10 a second, of the 100 and 100 that AWS allows an account. In an
  offline measurement with 500 VMs, the last of 50 wakes at once started its VM after 26 s; at the
  old pace it took 46.
- **Scrubbing no longer slows down with the number of keys** (#918; ADMIN §2.7). Everything that the
  server posts, logs or shows is searched for each secret it knows, two bots' keys for every
  participant ever provisioned among them. One look at the text now tells which of them it can hold,
  and only those are searched for. What is redacted is the same, character for character. In an
  offline measurement with 500 VMs, the console's collector spent 0.3 s of CPU a pass on it, where
  a search for each key took 10.9 s (the runs of Dec 23 that ended at 20:19Z and 18:46Z; ADMIN
  §2.7). With 2,000 keys, which are random characters, a long output takes about the time that it
  takes with none.
- **After an outage of Zulip's, the waker's bots take turns** (#918; SPEC §13.4.3), eight at a time,
  as they do at its start, and while it lasts each waits up to 30 seconds between its tries. An
  outage is one line of the journal for each kind of failure, not one for each try, and one more,
  `Waker: Zulip answers again each of the workshop's bots that had failed`. A bot whose poll still
  hangs then hasn't failed yet: if it times out later, both lines come again (#1639; ADMIN §1.8).
- **A message sent just before a restart of the waker, or while Zulip was away, wakes its VM however
  long the catch-up takes** (#918; SPEC §13.4.3). Its 5 minutes count from when its bot stopped
  listening, not from the bot's turn in the catch-up, which hundreds of participants, or a slow
  Zulip, put off by minutes; at its turn it may be 9 minutes old at most. What is left out is a line
  of the journal, with a count.
- While the starter is away, the waker asks for a start again until its message is 9 minutes old
  (#918), then writes `Wake not started: … (given up: sent over 9 minutes ago)` in its journal.
- **After a wave of starts, the waker still hears Zulip** (#918; SPEC §13.4). Its calls to the
  starter have threads of their own. They shared six with its name lookups, which each new
  connection to Zulip needs, and which waited behind the starts until the connection timed out.
- **The waker's owner check reads the owner alone** (#918; SPEC §13.4.1), `GET /users/<id>`, where a
  bot's entry holds IDs. It read all of the organization's users at each check, about three times a
  wake.
- **The waker may hold 4,096 files open** (`LimitNOFILE`, #918), in place of systemd's 1,024, which
  the connections of 500 participants' 1,000 bots exceed.
- Automatic disk growth's script reads `df` once more just before `ModifyVolume`, as it did, and
  now acts on it: `grow_disk.py --auto-threshold 85` requests no new `ModifyVolume` when the root
  file system is below 85% by then, its participant having freed space since the collector's
  read, up to about 30 minutes before (`freed`, not said, not counted). A file system finishing
  a growth within EBS's 6 hours still grows, at no cost. A row a `!retire` ended, which the snapshot
  may show a while longer, is skipped without its script, where `!grow-disk`'s refusal made one
  spurious "didn't grow" line (`retired`). ADMIN §3.4 and ORGANIZERS §7.2 say that a spare
  handed over by hand can't be grown, by `!grow-disk` or automatically (#1005).
- Automatic disk growth clears a VM's failed tries and its cap only on a read below 80%, 5 points
  under its 85% threshold, where any read below 85% did: a disk hovering about 85% was tried
  again at each rise, one more cap line or three more failing tries per swing. A workshop whose
  newest disk read of a running VM is older than 30 minutes, which grows nothing, is logged by the
  bots once every 30 minutes (#1005; ADMIN §3.4).
- **The console and `!status <slug>` show the tokens of each VM's recent turns** (#1108; ADMIN
  §4.1, §4.2). On the console, a column *Tokens (hour)*, to sort by, such as `Claude 3.4M, Codex
  120k`, and on a VM's page its turns, input, cache and output tokens for each backend. They are
  the tokens recorded for the turns that ended in the hour before the row's read: not what was
  used in that hour, and they can be less than what those turns used. A VM on a zab before 0.2.27
  shows `?`, and so does one last read more than an hour ago, such as a VM stopped since.
  `!status` of one VM has a line with the same numbers per backend, and none for a VM whose read
  has no figure; `!status` of several has no such line. `status.py --json` has the same figures as
  `tokens_last_hour`, and never a cost.
- `!upgrade-server`'s plan of a release without its own `## X.Y.Z`, such as an rc tagged before
  its version PR, whose tree holds CHANGELOG fragments, ends its CHANGELOG section with a line
  that counts them, which it doesn't show, and says how to see them all: ``(not shown: 3
  CHANGELOG fragments in changelog.d/, entries of this release too: at vX.Y.Zrc1, `python3
  tools/changelog.py show X.Y.Z` prints the whole section)``. Where git can't list them, the line
  says that whether there are any is unknown. The plan showed `## Unreleased`'s older entries
  alone, or that there was no section, and nothing said some were missing (#1281). The plan
  helper is the running release's, so this acts from the release after the one that ships it.
- Automatic disk growth's log line about stale reads judges each running VM by its own reads,
  where the workshop's newest disk read stood for all of them (#1299; ADMIN §3.4). A VM whose
  reads came back without the disk's use went unnamed for as long as another VM of its workshop
  was read, hours if need be, and the line named the workshop alone. The line now names, the
  oldest first, at most ten VMs whose last disk read is over 30 minutes old, or that have had
  none for over 30 minutes since the bots first saw them so, counting from their boot at the
  earliest, then how many more, once every 30 minutes for each workshop: `harvard-2026: alice,
  bob had no disk read for over 1800 s (2 of its 12 running VMs, the oldest 1900 s): …`. A
  snapshot from a collector whose EC2 read hasn't worked since its start forgets no VM's reads.
  A spare, which is never read, starts no clock: an adopted one counts from its adoption.
  Growth itself is unchanged: it always went by each VM's own read.
- **A replaced secret's old value stays scrubbed until the bots restart** (#1300; ADMIN §2.7,
  BOOTSTRAP §16). The bot reloaded its scrubber's secrets from disk before it scrubbed an apply's
  output, and the reload replaced the registry. So a step still using a secret's old value after
  BOOTSTRAP §16 installed a new one, such as the old GitHub token in git's Basic header, which
  works until §16 step 5, was scrubbed against the new value alone, and the old one could reach
  the saved output and Zulip. §16's check before the install, a quiet moment, avoided that in the
  documented procedure. Now a reload adds what it reads and drops nothing, in the bot and in the
  collector, so every value read since the process started stays registered until it restarts;
  the registry grows only by distinct values. The runner also registers the GitHub token it gives
  a step as it reads it. §16 keeps its check, which a server on 0.2.26 or older still needs.
- A progress edit that looks at the secrets' files while the bots' loop is reloading them reloads
  too, where it took them for read and could post a key the loop had seen but not yet registered:
  a reload records what it saw of the files only once their values are registered (#1320).
- **The bots' 👀 on a command is decided, and takes its place in the request budget, as the
  command is taken** (#1375; SPEC §4.10). The check that keeps the last third of the budget for
  answers ran in the reaction's own task, whose first step could come after the command's answer
  had taken a slot: always for an answer sent before the command's work first waits (a refusal,
  say), and, under Python 3.13 and later, at times for any. So at the reserve's edge whether a
  command got its 👀 depended on the command and on scheduling. The check now runs before that
  task is made, and the task starts at once, so that the reaction's request takes its slot
  before the command's answer.
- **The waker loses fewer messages, and checks each start in either mode** (#1407, #1639; SPEC
  §13.4.1). When EC2 can't be read during a wake, the message now waits for the next poll that
  reads it, instead of being dropped; so does a message for a VM's new owner that came while the
  previous row's wake was ending. One bot's failed owner check, such as a rate limit or a dead
  key, no longer holds back a message that the VM's other bot received too. The notice that a VM is
  gone or another's is sent again if Zulip refused it both to the participant and to the alerts
  channel, and is also sent for a message found at the waker's restart. In direct mode, a start
  now reads its VM alone just before, and compares its `participant` tag, as the admin server's
  starter does; its starts are made one at a time, in turns of half a second or more, as AWS
  takes two a second; and `systemctl restart` ends its run as it does the admin server's, so that
  the next run makes the starts still waiting their turn. At most six of
  the waker's calls to the starter are out at once, whatever the host. **Upgrade note:** the waker
  refuses a config in which a bot isn't named `codex-<slug>` or `claude-<slug>`, and then wakes
  nobody; `push_waker.py` writes no other name, so this concerns a config edited by hand. Before the
  upgrade, `sudo grep -n '^name' /var/lib/zab-admin/waker/config.toml` on the admin server, or the
  same for `/etc/zab-waker/config.toml` on a direct-mode host, lists the names (on the admin server,
  each workshop's own too).
- **A waker config damaged by hand is read, or refused, in words** (#1407). A `workshop` that is
  `true`, a number or a date no longer ends each pass of the wake monitor, of the waker-down check
  and of the console's collector: it opts nobody in, and the bot says `waker config missing` for a
  workshop whose waker is on in the server's record. The waker refuses such a value, in `workshop`
  or in `bots`, with a sentence.
- **The bot says when a waker entry is no longer its row's** (#1407; ADMIN §1.8). A waker entry
  keeps the VM and the Zulip ID or e-mail that the last `!waker on` wrote. Once the roster names
  another VM, or another user, for the row, as after a relaunch, a hand-over by hand or a new
  binding, the workshop's bot posts one line per row in `#<ws>-fleet-alerts`, topic `waker`:
  `⚠ alice's waker names another VM than the roster's: send !waker on alice.` It waits for two
  checks a minute apart with no plan of the workshop approved or applying. It changes no entry.
- **A waker config over 1 MiB, or nested too deep to parse, is one that can't be read** (#1407;
  ADMIN §1.8). The wake monitor and the waker-down check could take the first 1 MiB of a longer one
  as the whole, so that rows past it looked opted out; a nested one ended each of their passes, and
  the console's. Now such a config neither starts nor ends an alert, and no start is judged by it.
  It takes a config edited by hand, or one of thousands of bots.
- **A wake whose three starts fail says so, whether for want of capacity or past AWS's request
  limit** (#1639; SPEC §13.4). The participant is told `Could not confirm that your VM started,
  after three tries; please contact the organizers.`, and the alerts channel each try's error
  code. Before, only three starts without capacity were said: one that AWS refused for its request
  limit ended the wake, and told the participant nothing.
- **The waker never starts a VM that is no longer the row's, and says so** (#1407; SPEC §13.4.1).
  A row's waker entry keeps the VM that `!waker on` found. If that VM's `participant` tag has
  become another participant's since, as a spare's does when it is adopted, a message from the
  first one no longer starts it. When a participant writes to a bot whose VM is gone or
  another's, the bot tells them in a DM to ask the organizers for `!waker on <slug>`, and says so
  in the alerts channel, topic `VM wake failures`, at most once a day; before, nothing was
  said. A broken VM replaced by hand (ORGANIZERS §7.2) keeps its tag: send `!waker on <slug>`
  as that section says. In direct mode, `push_waker.py` refuses a VM tagged `zab-admin`, as the
  admin server's mode did. **Upgrade note:** nothing to run for a row whose VM was not replaced
  since its last `!waker on`; for one that was, send `!waker on <slug>`. A VM whose `participant`
  tag is neither its row's slug, in any case, nor a spare's, such as a GitHub login that the slug
  doesn't repeat, no longer wakes, and `!waker on` refuses it: send `!roster retag <slug>` first
  (#1522).
- **The waker's owner check costs less and refuses more** (#1449; SPEC §13.4.1). A stranger's
  message to a stopped VM costs no request to Zulip where the entry holds the participant's Zulip
  ID. A user whom Zulip's list gives without a boolean `is_active` is refused, no longer read as
  active, with one warning. While a read fails for want of an answer, each poll makes one check
  per VM instead of one per waiting message, and the journal names the read once: `Owner check
  deferred to the next poll: GET /users/<id> failed …`.
- **What an organizer sees of a stopped row, and of instances** (#1408; ADMIN §4.2, §11.2):
  - `!status` refuses a row whose `instance` names a VM tagged as another participant's when that VM
    is stopped too: `alice's VM i-… is tagged participant=bob, not alice: fix the roster's
    instance`, where it read `stopped`.
  - `!status alice` reads EC2 in every region of the roster, as `!status all` does, so that a row
    whose `region` cell is wrong reads the same in both.
  - `!roster show` has an `instance` column, `-` for a row without one.
  - A roster with an `instance` cell that is no EC2 instance ID is refused by the bot, with the
    row's name, before anything is planned, as every script refuses it.
  - The console's page of a participant's VM is their row's own VM's, or `no VM` (ADMIN §4.2 says
    which VM is a row's). An old VM that still carries their tag and isn't the row's keeps its line
    in the table, without a link.
  - The cost estimate charges a VM without an Elastic IP for its public address only while it runs.
    What was estimated before the update stays as it was.
- **The starter, the bot's plans and the collector recover by themselves when the instance's
  metadata service was late with their AWS credentials** (part of #1430). botocore asks that
  service once, for a second, as it makes a client, and each of the three kept the EC2 client it
  made then: one without credentials failed every call until its unit restarted, and while it was
  the starter's, no message woke a participant's VM. No such client is made any more: the request
  that finds no credentials fails as before (`NoCredentialsError` in the journal), and the next one
  looks again.
- **The waker wakes a VM for its owner when Zulip's bulk user list leaves the owner out**
  (#1449; SPEC §13.4.1). It looked each sender up in the bot's `GET /users` alone, so a
  participant that list left out, as #1093's late joiner was on Nov 21, never woke their VM once
  idle stop had stopped it: no `⏳`, no ⏰ and no answer. Now an ID that the bot's waker entry
  holds is read from `GET /users/<id>` at each owner check, and kept no longer: a deactivated user
  or a bot is refused at the check after the change, and so is an answer that doesn't give
  `is_active` and `is_bot` as booleans. A stranger's ID is never read there. A refused read, as of
  an ID that Zulip doesn't know, wakes nothing, and is a warning in the journal, once per ID:
  `Owner check: user <id>: GET /users/<id> (BAD_REQUEST, HTTP 400): refused (workshop=<ws>)`. A
  timeout, a 429 or a 5xx of that read is handled as the owner check's other requests' are (#1022):
  a wake waits for Zulip, `Wake delayed:`. A row bound by e-mail alone, with no Zulip ID, is still
  looked up in the bulk list alone, where a user without the two booleans is refused too.
- **The console's VMs table sorts by any of its columns** (#1515; ADMIN §4.2, ORGANIZERS §3.9).
  Each heading of a workshop's VMs table is a link to the page sorted by that column, and again
  the other way; the server sorts, from the request's query (`?sort=last-activity&dir=desc`),
  so no script is added and the content security policy is unchanged, and the order survives
  the page's refresh and a bookmark. A time sorts by the time, zab's version in release order (a
  release candidate before its release), a number by the number (idle stop's `off` first), the
  rest by their text with case aside; a row without a value in the column (`?`, `never`,
  `unknown`, blank, in State `unreachable`, and in zab a text that names no release, as
  `0.3.0.dev1`) comes last either way, and ties keep the default order, problems first. Any
  other query gives the default page, whose only change is that its headings are links.
- **A damaged number in a file no longer stops the collector or fails a console page** (#1582;
  ADMIN §4.1, §4.2). Only a file damaged on disk holds one: `NaN`, `Infinity`, a number too large
  for a float, or a time no clock reaches. One in the waker's status file could end every pass
  of the collector before it wrote its snapshot, and the console then went stale until the file
  was repaired; one in a snapshot, an open plan or an audit record could make a page answer 500.
  Now the collector reads such a number as unknown, and the console shows such a time as `?` (a
  VM's last wake as none) and sorts its row as one without a value. A workshop's waker whose own
  last-served time can't be read shows `waker down since ?`; an `Infinity` there, as any time
  later than now, still reads as up. When the snapshot's own time can't be read, the workshop
  list says so, not that there is no snapshot yet.
- **A waker status file nested past Python's limit no longer stops the console's figures** (#1627).
  It counts as unread, as one cut short does. The waker writes no such file.
- **The console checks a VM's `participant` tag before it shows the VM as a row's, in a roster that
  names a VM by its `instance`** (#1627; ADMIN §4.2). By the rule `!status` has, the tag must be
  the row's slug, a spare's name or the tag in the row's `host`. With any other tag, a VM that the
  row's `instance` names by mistake, or an old one at an address the row had, is no longer shown
  as the row's; before, the console could show another participant's VM under the wrong name. One
  case is wider than `!status`'s: a VM tagged with the row's own slug in another case, which
  `!status` refuses, stays the row's; so does one with a space beside the slug, but not where the
  row names it by its `instance`. A roster that names every VM by its address reads as before.
- **A `ready_at` that is no time, in a damaged status file of the waker, no longer hides an
  outage** (#1627; ADMIN §1.8): one that is not finite, or is past 2^53, counts as none, so the
  alert, `!status` and the console say the waker is down since its config was written. Before, one
  such value ended every check, so that no workshop's alert went out, or read as up. Nor does a
  value of a wrong type in that file, or in a kept status read, stop the console's snapshot.
- **A minute of trouble at EC2 no longer loses a wake** (#1639; SPEC §13.4). When EC2 answered a
  start with a fault of its own (`Unavailable` or `InternalError`, say), the waker dropped the
  message. It now tries again after 60 and 120 seconds, as when EC2 has no capacity, and tells the
  participant and the organizers only when the third try fails too. Their notices now say that no
  start was confirmed, since EC2 may have made one that it answered so.
- **Wakes outlast a restart of the waker or of its starter** (#1639; SPEC §13.4.3). `!waker on` and
  `!waker off` restart the waker; a deploy and a library update restart both. A wake that the
  waker's exit cuts short leaves no cooldown, and the next run, which catches up on the messages of
  the last few minutes, asks for its start again. A start that finds the starter away, or that it
  never answers, is asked for again at the waker's next poll. The starter still reads the VM before
  each start, and starts one at most once in 30 seconds. In offline measurements with over forty
  wakes at once, none was lost at any of these restarts. The waker's process no longer waits, before
  it ends, for the starter's answers, which could take minutes when EC2 was slow: the starter
  finishes the starts it has, unless it is stopped too. A message whose wake ended so, or because
  EC2 couldn't be read, is given up once it was sent over nine minutes ago (#918), with a line in
  the waker's journal: its sender isn't told, and writes again.
- **A start that the starter can't record is told to the organizers** (#1639; SPEC §13.4, ADMIN
  §1.2). When the disk is full after the start's line in its log, `starts.json` can't be written and
  no start is made. The starter then answered nothing, and nobody was told. Now it answers
  `unlogged`, as when the log itself can't be written, and the organizers are told, as of any
  refused start (#1746, below). On a full disk the waker may be unable to write its own records
  either, which ended each wake before its start was asked for, with a line in the journal alone. It
  now keeps them in memory while it runs. If a waker can't open its store at its start, as on a full
  disk after a clean stop, it wakes nothing until there is room.
- **Many VMs woken at once start sooner** (#1639; SPEC §13.4.1). When participants write to their
  stopped VMs in the same moment, as after a break, their wakes no longer queue for one EC2 read
  each: one read serves all that wait for it, and the starter gives starts turns of their own, 3 at
  once and then 2 a second, within AWS's limit. In an offline measurement with over forty at once,
  the last start came after 23 s, where 0.2.26 took 79 s. A start that AWS still refuses for its
  limit, which an organizer's `!start` or a rollout shares, is tried again after one minute, then
  two. Which VM may start, and for whom, is unchanged.
- **A waker that runs but can't read EC2 is said to be down** (#1746; SPEC §13.4, ADMIN §1.8). When
  every read of the VMs fails, because the starter has no credentials or EC2 doesn't answer, no
  message starts a VM; before, only the waker's journal said so until its next restart. Now the
  workshop's bot posts `⚠ waker down since …` in the alerts channel, topic `waker`, 5 to 7 minutes
  after the reads began to fail, and `✅ waker back` once one works again; `!status` and the console
  say it meanwhile. A short outage of EC2's answers (a few minutes) usually posts nothing.
- **A start that is refused is said to the organizers** (#1746; SPEC §13.4). When AWS refuses to
  start a participant's VM (`UnauthorizedOperation`, say), or the server's starter can't write its
  start log (`unlogged`), the waker doesn't ask again before their next message, and before told
  nobody. It now posts the VM, the slug and the error code in the alerts channel, topic `VM wake
  failures`, at most once a day for each VM, and that a deployer needs to look. The participant is
  told nothing. Three starts that fail for want of capacity, for AWS's request limit or by a fault
  of EC2's have a notice of their own (#1639, above).

**The files host**

- **A live link moves when its owner opens the new version, so a link holder can't stall it**
  (#1112; `workshop/files/README.md`, *Live links*; SPEC §10.7). Anyone holding a dashboard's
  live link could ask its recheck every 10 seconds. That kept the repository's 4 moves a minute
  spent, so the owner's next `zab share --live` left the link on the old version until the
  hourly check, up to about an hour. It also spent the repository's 30 revocations an hour in
  about 15 minutes. The server now moves a live link when the new share is first opened, which
  `zab share --live` does right after pushing it. That takes the new share's commit, which only
  its owner knows. The recheck no longer moves anything. It lists the repository's refs on
  GitHub, with no API call while the link's ref is there, and only a ref the owner deleted
  spends the revocations' budget, so the first recheck after a revocation takes the link
  within about 10 seconds, even while someone holding it asks the recheck too. That holds while
  the hour's listings last, a quarter of them at most for one repository (#1219, #1287, below).
  `zab share` works with the server before
  and after the update. The release needs `!upgrade-files` after `!upgrade-server`:
  `workshop/files/server.py` changed, so its `files_tree` differs. While someone floods the
  recheck, a `zab share --live` of a release before this one may report a failed move that the
  opening made (below): its VMs take the fix at their rollout.
- **The bootstrap's scratch repository, made after a check of `gh`'s role** (#1181;
  `workshop/files/README.md`, *The scratch repository, in B*; BOOTSTRAP *Before you start*,
  item 6). A deployer whose `gh` account wasn't an owner of the organization met GitHub's 403
  at `gh repo create`, after the steps before it had run. The README now gives the block that
  makes the repository, private, and turns off its Actions. It checks first, before it changes
  anything, that the account is an owner of the organization, or admin on a scratch repository
  that is there already, and otherwise stops, naming both ways out: sign `gh` in as an owner,
  or have an owner make the repository as the block does and grant the account Admin on it. A
  repository that is there already is taken only as the block makes it (its description, one
  commit with a short `README.md` alone, no tag), so a mistyped name that reaches a
  participant's repository stops, nothing changed in it, its contents not shown.
- **needrestart no longer restarts the files host's units; `zab-files` takes library updates up
  itself, at a quiet moment** (#1186; `workshop/files/README.md`, *Library updates*). needrestart
  restarted every service that maps a replaced library after an unattended upgrade, which could
  cut an update's run or the checks after its switch.
  - `/etc/needrestart/conf.d/zab.conf` (`workshop/adminserver/files-host/needrestart.conf`) keeps
    the files service's units (`^zab-files(-.+)?\.service$`) out of needrestart's restarts; a
    direct-mode waker's stays in. The in-band update's bootstrap installs it, before its first
    install too, and removes it while the running release has none, as the hand *Rollback* does.
  - `zab-files` reads its own mappings every 10 minutes. Once a file it runs was replaced, it
    exits with 75 (EX_TEMPFAIL) for systemd's restart, at the first moment no update is under way
    and no request is in flight (about a minute at most). It leaves out the mappings needrestart
    leaves out (temporary files, JIT code, devices), and restarts at most once an hour for the
    same files.
  - `zab-files-update` is a new process each minute, so it runs on the new files from its next
    run.
  - **Upgrade.** This changes the files host's code (`workshop/files/server.py`,
    `files-host/needrestart.conf`), so its `files_tree` changes: the release needs
    `!upgrade-files` after `!upgrade-server`. The helper can't install the drop-in, so a files
    host bootstrapped before this release keeps none. needrestart may then restart `zab-files`
    and the helper's run itself after the daily upgrade, which matters only for an update
    applying at that moment. The upgrade starts between 06:00 and about 07:00 of the host's
    clock (UTC on Ubuntu's EC2 images), or within the first hour after a boot that missed it
    (the timer's random delay applies to its catch-up too), and runs some minutes; an update
    takes about 12. On such a host, don't apply an `!upgrade-files` from 05:45 to 07:30 of its
    clock, nor in the first 90 minutes after a boot unless `apt-daily-upgrade.service` has run
    since (the README says how to tell).
- **The bootstrap's README says how to start the update helper's timer that a cut paste left
  stopped, and what to run after a power loss in step 7** (#1138; `workshop/files/README.md`,
  *The timer, after a cut*). Between step 7's stop of the timer and its `enable --now`, the
  block's clean-up enables and starts the timer on every way out, a Ctrl-C included, but nothing
  runs after a `kill -9` or a power loss, and a sudo that fails inside the clean-up starts
  nothing. The README gives a block that asks systemd and runs `sudo systemctl start
  zab-files-update.timer` where the timer is enabled and stopped, with what it prints, and says
  that a reboot or a paste of the block again starts it too. After a power loss during step 7's
  own run, where that run was an update, a paste can stop short of step 7, so the README has the
  helper's run started first, with what it prints. Where that run ends `broken` on a first
  paste, whose timer starts no run, it has each of the helper's three tries at its rollback
  started by hand, until the release serves or `broken`'s procedure by hand is left; a line
  about the service alone, which no try counts, goes to its own paragraph instead.
- **The bootstrap's apt step removes no package and asks nothing** (#1162; the block's step 1,
  where a host without the helper lacks `python3-venv`, and the update by hand's step 2, which
  run the same command, as a test pins). `apt-get install` takes `--no-remove`, so that apt
  stops, with nothing installed, where the install would remove a package (`-y` alone would
  remove one that isn't essential), and `-o Dpkg::Options::=--force-confold`, so that a
  configuration file changed on the host is kept with no prompt, which
  `DEBIAN_FRONTEND=noninteractive` doesn't cover. The words say no more than apt does: the
  block's line is now `ok: python3-venv, installed with apt-get` (it said "from the
  distribution's archive", which nothing checks: a PPA among the host's sources counts too,
  and so does a package left unpacked on the host, which apt only configures), and its
  comment no longer says the lock's timeout waits out unattended-upgrades: only the install
  waits for dpkg's locks, and `apt-get update` stops at once while another apt holds the lists'
  lock, before anything is installed. Step 2 now chains the install on the update (`&&`), as
  the block does, so that a paste there skips the install where `apt-get update` exits non-zero,
  as at the lists' lock (an update that only warns of a source out of reach exits 0, and the
  install runs, as apt's own lines say). Tried live on a test files host without
  `python3-venv`.
- **A Ctrl-C during the first install says to paste again** (#1162, from Codex's review of
  #1154; `workshop/adminserver/files-host/first.py`). One in the relay's last reads of the
  journal, after `systemd-run --wait` returned, said `goes on in its unit` of an install that
  had ended, and pointed at `journalctl -f`, which then waits for lines that never come. The
  launcher can't tell that case from one where the install still runs (systemd-run may return
  just before the Ctrl-C, or for it), so every Ctrl-C now says the printing was cut, not the
  install, which may be at work still, and to paste again, whose step 1 says whether it is.
  The exit is 130, as before. `first.py` is the files host's code, so the release's
  `files_tree` changes, and it needs `!upgrade-files`.
- **No update can start under a bootstrap paste on a host bootstrapped already, and nothing is
  checked by hand before one** (#1164; `workshop/files/README.md`, the block, before its step 3).
  The helper's timer polls once a minute, so a request approved just before a paste could start an
  update while steps 4 to 6 rewrite the files it verifies with and read the running release's units
  and Caddyfile; the README asked the deployer to check `systemctl show … zab-files-update.service`
  first, and that no `!upgrade-files` be approved meanwhile, which a check by hand can't hold for
  the minute after it. The block now stops the timer before step 3 where it runs (enabled, or
  disabled, as a `disable --now` cut midway leaves it) or its start is pending (a job queued, as at
  a boot, which the stop cancels), and, wherever the helper's units are installed, waits up to a
  minute for a run of the helper's under way, or a start the timer queued, to end, as step 7 does;
  it stops if one still runs, with nothing from step 3 on changed. Every way out from the timer's
  stop on starts it again, enabled or not as it was; a timer that was stopped, by hand say, stays so
  until step 7. A request approved during the paste is taken by step 7's own run, as before. Where a
  paste cut before step 7 installed the units and never enabled the timer, the helper's run is
  waited for all the same, and the timer stays off until step 7; a first install's host, with no
  units, has nothing to wait for. Step 7's own wait now asks for a pending job too. Tried live on
  test files hosts, idle, during an update and at a first paste.
- **Step 8 of an update by hand moves the helper's status aside where the helper never took a
  request, whatever the admin server answers but a `2xx`** (#1164; `workshop/files/README.md`,
  *Updating a running server*, step 8). It moved it only at `404`, which kept the old status, and
  the timer off, while the admin server didn't answer, though only a request taken before can be
  replayed, and a run that reads none writes `ready`. Its block now asks root first whether
  `taken.jsonl` holds a request, as *After an update by hand* does: at `none taken`, any answer but
  a `2xx` (each a body the helper reads as a request, a `200` whose body was cut included) moves the
  status; at `requests taken`, only `404`, as before. It asks within the helper's own 30 s. It also
  says that a request whose `expires` hasn't passed may be a killed apply's, served until its
  `expires` (25 minutes after it was published) and after, and to run the block again until it says
  `moved aside`.
- **A bootstrap paste cut between Caddy's new file and its restart is put right by the next**
  (#1167; `workshop/files/README.md`, the block's step 6). A paste whose session was lost, or
  that was ended with Ctrl-C, after the release's Caddyfile was in place and before Caddy's
  restart left that file under a Caddy that ran the one before: the next paste took the file on
  disk for what Caddy ran, said `already`, and stopped at step 7, the old configuration still
  serving, until `sudo systemctl restart caddy` by hand. The block now puts down a mark,
  `/etc/caddy/Caddyfile.restart-pending`, before it puts the file in place, and removes it once
  Caddy has restarted with it and served `files.css`; a paste that finds the mark restarts
  Caddy and checks it as the cut paste would have, and puts the old file back if that fails.
  Where the old file couldn't be put back after a failed check, the next paste likewise
  restarts and checks Caddy with the release's file again, where it said `already`. Tried live
  on a test files host, with a paste cut by hand at that point.
- **A live link's move cut short is finished at the next recheck** (#1219;
  `workshop/files/README.md`, *A move cut short*). A move that the server cut between taking
  the new share and pointing the link at it (a lock's timeout, a restart), a first run's
  included, waited for the hourly check, since the retried opening serves the share without a
  move. The live recheck, which `zab share --live` asks, now finishes it, under the
  repository's gate after a fresh fetch, so never back past a newer version, and only to a
  share the server holds already, at the cost of a fetch and one API call. The same recheck
  follows a live ref put back to a version the server holds, which `zab share --live` does
  after a failed opening from #1219's bridge half (#1284). A git error in a recheck, the
  finish's or any other, answers 503, never the 404 that the bridge takes for a revocation,
  and a ref lock that a restart left is swept first.
- **Rechecking a share or live link whose ref is listed no longer spends the budget its owner's
  revocation needs, while the hour's listings last** (#1219; `workshop/files/README.md`, *Share
  links* and *Live links*; SPEC §10.7). The listings are 3,600 an hour for every repository, and 900
  for one (#1287): someone holding one live link with ten versions can spend their repository's in
  about 14 minutes, and its revocations then wait for the hourly check only once its share rechecks'
  budget below is spent too. A renamed repository is an exception too: its refs can't be listed
  under the old name, so its holders' rechecks and its owner's revocation share the rechecks' budget
  below.
  - A share's recheck (`POST /_zab/recheck/<repo>/<sha>`, which `zab share --revoke` asks) now
    lists the repository's refs first, as the live recheck does, and answers `kept` while the
    share's ref is there, with no API call. Anyone holding a share link, or a live link, whose
    redirect names its current share, could ask that recheck every 10 seconds and spend the
    repository's 30 share rechecks an hour in about 5 minutes; the owner's revocation then
    waited for the hourly check.
  - A revocation, a recheck that finds a ref gone, which only the owner can make so, has a
    budget of its own: 30 an hour for each repository, 120 an hour for all of them. It checks
    every share of the repository the recheck's share or link came from, so one revocation
    takes every version of a live link. The share rechecks' budget, also 30 an hour for each
    repository and 120 for all, is left to rechecks whose refs can't be listed (a renamed
    repository, or the hour's 3,600 listings spent). Four repositories' rechecks could spend
    those 120 for every other repository before.
  - With the hour's listings spent, the live recheck answers 503, and a share's recheck still
    checks, on the share rechecks' budget, every share of its repository, so `zab share
    --revoke` can stop a live link's current target through it.
- **One repository's rechecks spend at most a quarter of the hour's listings, and a revoked
  share's URL answers at once** (#1287; `workshop/files/README.md`, *Live links*, *Limits*;
  SPEC §10.7). Someone holding one live link with ten versions could spend the hour's 3,600
  listings for every repository in about 55 minutes; each repository now has 900 of them, past
  which its own live recheck answers 503 and its share rechecks check by the repository's ID, as
  for refs that can't be listed. The live recheck finishes a cut move only to a commit GitHub
  lists under a share ref the server follows, so a nested ref no longer spends a recheck, a
  fetch and an API call at each recheck. A revoked share's URL answers 404 without a fetch, so
  `zab share --revoke`'s probes of a live link's versions no longer wait 5 seconds each. A
  deployer's `unshare` of a link recorded but not taken yet can no longer be undone by the
  hourly check taking its version at the same moment; that check makes a discarded mirror
  within the new mirrors' budget, as requests do; and `unshare` of a share lists the shares
  once.
- **A revoked share's files no longer stay on disk after a failed deletion, and a first run's
  live link cut short is no longer lost with its mirror** (#1287; `workshop/files/README.md`,
  *Share links* and *A move cut short*). A deployer's `server.py unshare` whose ref deletion
  failed, a lock left in the store say, said `revoked` and exited 0, and nothing deleted the
  ref later while GitHub still had it: the share was never served, but its files stayed. A
  revocation now removes git locks older than 35 seconds first, `unshare` exits 1 and says so
  while a ref stays, and the hourly check deletes the ref of anything recorded revoked. A first
  run's move cut between taking its share and writing the link, with the mirror discarded since
  (as while the service is stopped), answered its recheck 404, which a `zab share --live`
  before #1284 reads as the organizers' revocation, and the hourly check never took the link.
  The server now records the link's repository ID before taking its share, so the recheck
  finishes the move, and the hourly check makes the mirror again for it, or revokes the token
  once that fetch shows its ref gone, as a failed run deletes it; a deployer's `unshare`
  revokes such a recorded link too.
- **A rollback left `broken` on a first paste is tried again only while its count of tries
  rises** (#1295; `workshop/files/README.md`, *The timer, after a cut*, and `broken`'s *Paste
  again first*). The block that starts each of the helper's three tries by hand now prints its
  markers, `switch-pending` and `rollback-pending`, whose `"attempts"` is the count, before the
  run and after it, and the README says to start the next while that count rises, and once more
  after a run that counted none, stopping once a run leaves the markers as it found them and
  says what the run before it said. Some `broken` lines count no try and come back the same at
  every run, and the block named only two of them: a marker of another version, `… don't say
  which of its steps it made` and `… is missing, and no cut switch or rollback explains it` go to
  `broken`'s *Anything else: stop*, a line about the service alone to its own paragraph, and the
  disk's own error to *Paste again first*, whether `/var`'s disk refused the count or `/opt`'s a
  switch's rename put back. The run more puts right a step whose sync failed after it was made,
  a marker's removal or a cut switch's rename put back. A disk's error where the count rose is no
  longer said to count nothing: the helper wrote the count, then the rollback's rename in `/opt`,
  its unit in `/etc` or its markers' removal failed, and each try against that disk spends one of
  the three. *Paste again first* says so, and checks all three directories' disks.
- **The bootstrap reads a unit's state and its pending job in one answer of systemd's** (Codex on
  #1297, folded into #1295; `workshop/files/README.md`, the block). Its stop of the helper's
  timer before step 3 and its wait for a run of the helper's read `ActiveState` and `Job` apart,
  so a queued start of the timer that began between the two reads showed in neither: the paste
  could leave the timer running under steps 4 to 6. Both now come from one `systemctl show -p
  ActiveState -p Job`. The wait for a run reads both the same way: there, a oneshot's start job
  stays through `activating`, and two reads were safe (#1348).
- **Step 8 of an update by hand withdraws a request served after the wait only by the nonce noted
  first** (Codex on #1297, folded into #1295; `workshop/files/README.md`, *Updating a running
  server*, step 8). After waiting out a request's `expires`, it said that a request still served
  was a killed apply's, but a new apply may have put its own there meanwhile, and a withdrawal by
  the nonce served then would take it. The README now has the nonce and `expires` noted at the
  first read, a request with another nonce waited for in turn, and the withdrawal made by the
  nonce noted, whose `expires` is past; it says what `another request, kept` means.
- **The update helper starts `zab-files`, and has it answer, when it finds a cut switch's
  release in place with its marker** (#1336, from #1305's review). Its run removed the marker,
  said `rolled back: cut` and started nothing, and no run after it looks at the service at that
  phase, so a `zab-files` that was down and not retrying then (one that exited 78, which the
  unit doesn't restart, or one stopped by hand) stayed down, under a status that said the
  release before serves. The double fault #1305's review named (a power loss between a switch's
  renames, then `/opt`'s sync failing at the put-back) doesn't by itself leave it so: the
  unit's `Restart=on-failure` retries a start that found no release every 5 seconds, and it
  serves again within about 5 seconds of the put-back's rename (systemd 255, #1363's review).
  That run now starts the service and has it answer (its unit active, `files.css` on its port)
  before it removes the marker. Where it doesn't answer, the run says `broken` and keeps the
  marker, so each run after starts and asks it again, a run cut in that wait included; a
  running one is left as it is. A run that finds no marker at `rolled back: cut` still leaves a
  `zab-files` stopped by hand alone. The helper that recovers is the running release's: after
  `!upgrade-files`, this acts from the update after the one that ships it; a first install's
  paste runs it from the copy of the release it installs. The README's *The timer, after a
  cut* keeps its `systemctl start zab-files` at `rolled back: cut`, for a helper from before
  this, and `broken`'s *A line about the service alone* takes that marker too.
- **A bootstrap paste cut by a lost connection at step 6 no longer starts a timer it never
  stopped** (#1374; `workshop/files/README.md`, the block, step 6). The clean-up's trap tested
  `STOPPED` as it ran: with bash 5.2, a hangup acted on just after the shell forks a command
  runs the EXIT trap at once, before the shell waits for that command, and the trap's first
  simple command waits for it and takes its status, here that test, and so started the update
  timer on a first paste, before step 7 enabled it, where the helper's run then started on a host
  whose bootstrap wasn't done. The block now sets one of two traps, the timer's start in it or
  not, as step 2 left `STOPPED`, and no trap of the block tests anything. Paste the block as
  before; nothing else changes.
- **The update helper has `zab-files` answer after every recovery that puts a release back**
  (#1376, from #1363's review). Three of its recoveries started or restarted the service and
  took a start that succeeded for one that serves: a switch cut between its renames, with its
  marker or without one, and a rollback cut between its renames with no marker (one made by
  hand). `zab-files` is `Type=simple`, so `systemctl start` returns before the server can exit,
  and one that exited at once (78, for a missing organization, which the unit doesn't restart)
  was left down at `rolled back: cut`, which no run after checks, under a status that said the
  release before serves. Each now asks the service to answer (its unit active, `files.css` on
  its port), as #1336 made the branch of a switch cut before its renames do, and keeps the
  switch's or the rollback's marker until it does: a cut found with no marker gets the one its
  own switch or rollback would have written, first. Where the service doesn't answer, the run
  says `broken`, and the runs after it start it again and ask, a run cut in that wait included.
  A switch's recovery starts the service, which leaves a running one as it is; a rollback's
  restarts it with the unit saved for it and checks its journal too, as any rollback does,
  three tries in all. One stopped by hand with `/opt/zab-files` in place and no marker is still
  left alone, unless the status says `broken`: then the next run starts it and checks it, as
  before (#1124). The README's *The timer, after a cut* keeps its `systemctl start zab-files`
  at `rolled back: cut`, for a helper from before this.
- **The README's block for a run of the helper started by hand reads its lines by time**
  (*The timer, after a cut*). It read them by the run's `InvocationID`, which systemd forgets
  once a run ends well with the timer off, so it showed nothing on that path (#1363's live
  check, on systemd 255).
- **A share made for a time ends by itself** (#1595; `workshop/files/README.md`, *Share links*,
  *For a time*). The host reads a share's `Days: N` line, which `zab share --days N` writes, at
  each request, and serves the share until N days after its commit's date, its responses cached
  no longer (`max-age` the seconds left, `must-revalidate`, `Expires` its end); then every URL
  of it answers `410` with a page in a share's words, which holds nothing of the share. A limit
  that doesn't read (two lines, a value out of range) ends the share at once, as does a share
  commit over 256 KiB, which `zab share` never makes, and whose message the host doesn't read;
  a revocation still answers the plain 404. Shares without the line are served until revoked,
  as before, whatever their commits' dates. `server.py shares` shows the end after a limited
  share's date. Roll out in this order: `!upgrade-files`, then the release to the VMs. Before
  any rollback by hand to an older release, which would serve those shares until revoked,
  revoke each line of `server.py shares` that shows `, ends `.
- **An answer's link now ends 30 days after its answer: once the files host is upgraded, every
  answer's link older than 30 days stops opening** (part of #1595; SPEC §10.7;
  `workshop/files/README.md`, *An answer's link ends*). A turn snapshot, the copy of the
  repository an answer's links open, is served for 30 days after its commit's date, which the
  VM's clock gave it; this holds for the snapshots and links made before the upgrade too, from
  the upgrade on. Then every URL of it, whatever its path, answers `410` with one page, which holds
  nothing of the snapshot: the link has ended, its files may still be in the participant's
  repository, and to get a link again, ask the agent to link the file again, or for a share link
  to pass on. A snapshot's responses are cached until its end at most (`max-age` the seconds
  left, `must-revalidate`, `Expires` its end), where they were cached for a year; a browser's
  copy from before the upgrade keeps its year. Share links and live links are served as
  before, until they are revoked, whatever their commits' dates, or a share link made for a
  time (`zab share --days`) until its own end. A link the host never knew
  stays the plain 404. The
  30 is the host's: a line `ZAB_FILES_SNAPSHOT_DAYS=<days>` in `/etc/zab-files/zab-files.env`, 1
  to 3650, changes it (README §3); nothing turns the rule off, and any other value stops the
  service at its start with status 78, so that an `!upgrade-files` with one is refused before its
  switch. A path under a commit the host doesn't know yet now fetches whatever it is, so that no
  path of an ended snapshot answers otherwise than another. The quickstart, ORGANIZERS §4.1,
  "Start here" (new sandboxes) and the agents' instructions (from the next `!rollout`) say that
  an answer's link opens for 30 days. Updating the host by hand: the snapshot link of its step
  0.1 is an answer's from the last 29 days, or the selftest's, since an older one answers 410
  after the update, which step 7 would take for a failure.
- **A deployer can now revoke an answer's link on the files host, after the participant's VM
  has ended: `server.py unshare-answer <repo> '<link>'`, or `server.py unshare-answers <repo>`
  for every answer the host has fetched** (part of #1596; SPEC §10.7; `workshop/files/README.md`,
  *Share links*, *By hand*).
  The command records the answer's commit in the repository's share store (`zab-revoked`),
  which every request reads first. From then on every URL of that commit under the repository's
  name answers the plain 404 at once, even while its turn ref is still on GitHub and in the
  mirror, and even after it is pushed again under another ref. Nothing is deleted, and nothing
  is pushed to GitHub. A
  repository with no share store gets one, a directory with its lock and that record, and the
  command makes no API call. `unshare-answer` takes the whole link, or the 40 hex digits that
  follow `/<repo>/` in it (#1606); anything else is refused, exit 2, before anything is read. A
  commit the store keeps as a share or a live link's version is
  left to `server.py unshare`. An answer the host hasn't fetched is refused, `no such answer of
  <repo>`, exit 1, with nothing recorded. `unshare`, its shares and live links, and every request
  run as before. ORGANIZERS §5.9 and its troubleshooting row say so. It reaches a host by
  `!upgrade-files`, before or after the VMs' release.
- **A request of a share's or an answer's link costs the host little, whatever its commit** (#1599,
  #1600; SPEC §10.7; `workshop/files/README.md`, *An answer's link ends*, *Operations and bounds*).
  The host reads a commit's date and time limit once, and keeps them in memory for the last 4,096
  commits it read; each request still reads the refs and the record of revocations, and compares the
  end with the clock. It reads a commit no further than its header unless it is a commit of 256 KiB
  at most, and never the commit's parents: a turn ref at anything else (a tag, or a commit with a
  long message) answers the plain 404. The bridge's snapshot commits carry a line or three, so no
  answer's link changes; only a ref pushed by hand loses its link. A fetch is unchanged: git still
  reads whole each commit at a ref of the repository it fetches.
- **`server.py unshare` revokes a live link that only the mirror names** (#1386): one that was
  fetched and whose first version was never opened. It said `no such share`, and in a repository
  with a share store the next hourly check then took the link. By its name, its link or `all`, it
  is now recorded as revoked. With a
  mirror that can't be read, the command says so, revokes the rest, and exits 1.
- **Smaller changes to the host's own commands and checks** (#1606). Before the command says
  `revoked`, the system is asked to write the revocation to the disk, its record's replacement
  and a new store's entry included; a disk that fails just then is reported by the kernel's log,
  not by the command. A record that can't be read or written is
  said so, no longer as `the store is busy`. `unshare` takes the link of a repository whose name
  is 32 or 40 hex digits. `unshare-answer` makes no store for a repository when there is nothing
  to record. One repository whose store can't be checked no longer stops that hour's check of
  the later ones; the journal says `share check failed repo=…`. `share check: … repositories with
  shares` no longer counts a store that holds only a record of revocations.
- **The files host's journal says when a bad `ZAB_FILES_SNAPSHOT_DAYS` refused an
  `!upgrade-files`** (#1599): `journalctl -u zab-files-update` there has `the staged server doesn't
  answer files.css: it says "not a number of days: …"`, where it had the first half alone. In
  Zulip the result says `refused` and names that journal, as before. The helper of the release
  that runs says it, so from the update after this one on.
- **The host's commands say more when they can't revoke** (#1606). `unshare`, `unshare-answer` and
  `unshare-answers` run as another user than `zab-files`, root included, end at once with one line,
  exit 2, where `unshare` could end in a traceback. A full disk no longer stops `unshare` at the
  first link it can't record. `unshare` says when the repository's mirror was cut short as it was
  made, and exits 1. An hourly check that
  can't record a revocation says so in the journal, `share check: … not revoked: …`.
- **The files host's README says how to remove a live link's version for good, step by step**
  (#1386; *Live links*): every ref at its commit deleted on GitHub, a turn ref pushed by hand
  included, then a restart of `zab-files`, a fetch, and `shares <repo>`. "A minute later", which
  it said before, was no bound: a slow check can take a version later than that from a mirror it
  fetched before the deletion. *Rollback* now says to open an answer's link from the last 29
  days (#1599), since step 0.1's may have ended by then. It also says that at `rolled back: cut`
  no later run of the update helper checks a service that an earlier helper left down (#1441),
  and that `unshare-answers` may leave out an answer fetched while it runs (#1606).
- **When the files host can't read a repository's record of revoked links, it stops serving that
  repository until it can** (#1606; `workshop/files/README.md`, *The record*). It took such a
  record for an empty one, so every revoked link of the repository could open again. Now each of
  its links answers 503, `Retry-After: 300`, and the other repositories' links are served as
  before. The journal says which repository and why, once for each cause (for 256 repositories at
  most at a time), and the README says how to put it right. A repository with no record yet is
  served as before. **Upgrading:** `!upgrade-files`. A repository whose record can't be read
  already is refused from the restart on, and `!upgrade-files` doesn't say so. Once it ends, on
  the host, `sudo journalctl -u zab-files --since -1h -o cat | grep 'record unreadable'` prints
  the first share check's line that names it, and nothing when there is none.
- **The hourly check says when it can't check a repository's share links** (#1606;
  `workshop/files/README.md`, *Another part of a store that can't be read*). While a store's
  `zab-share-ids` can't be read, the check revokes no link of that repository, nor ever a share
  that the file has lost. Its line in the journal said `revoked 0`, as when all is well; it now
  ends with `; not checked, record unreadable: alice (zab-share-ids: Permission denied)`, or
  `(zab-share-ids: a share without its ID)`. `unshare` revokes such a share by hand.
- **A revocation no longer deletes the files of other share links when part of a repository's share
  store can't be read** (#1606; `workshop/files/README.md`, *Another part of a store that can't be
  read*). With the directory of the shares' refs closed to the service, by a `chmod` or a `chown`
  by hand say, git took it for empty, and the prune after a revocation, by hand or by the hourly
  check, deleted every share kept there for good. Now what is revoked stops, nothing is deleted
  while that directory can't be listed, or the store's `packed-refs` is empty (a failing disk, say),
  and the hourly check deletes the revoked files once that is put right.
  `unshare` says that the files stay, and that a share it can't see isn't revoked, and exits 1;
  the journal says why.
  - The lists of the shares' GitHub IDs and names are no longer written over when they can't be
    read: a new share of that repository waits, 503, until they can.
  - `zab share --revoke` was told `Not found` of a share that the host couldn't look up, and said
    that the link no longer opens; it opened again after the repair, until the hourly check. The
    host now answers 503 to that check.
  - The hourly check says when it can't list the share stores at all, where it said `0
    repositories with shares`.
  - `server.py purge` names what it couldn't delete, and exits 1, where it said `removed mirror`
    and exited 0.
  - What an earlier prune deleted isn't brought back: such a link says `This link has ended`, and
    the participant's agent can make a new one with `zab share`.
- **A revocation on the files host is no longer voided by a write cut short or by a bad byte in its
  record** (#1608; SPEC §10.7; `workshop/files/README.md`, *Share links*, *The record*). Each
  revocation of a share or a live link was appended to the repository's `zab-revoked`, which every
  request reads. An append cut short, by a full disk or a kill, left part of a commit with no
  newline, and the next append ran onto it: `server.py unshare` then said `revoked`, while the link
  opened again at the next fetch of its ref, still on GitHub. One byte that is no
  ASCII anywhere in the record voided every revocation of the repository. Now every write puts the
  whole record in a file of its own in the store, which then replaces it, under the store's lock: a
  write that fails changes nothing, and is reported as before (`not revoked: …: the store is busy:
  try again`, in other words since #1606). The record is read as before, its words split at
  whitespace, but a word that is no commit or token, a fragment or one with such a byte, now revokes
  nothing by itself, and the others hold. A record already cut short is repaired at its next write,
  which leaves such a word out. A fragment alone is what a write reported as failed left, so nothing
  that held is lost. But an `unshare` that said `revoked` on a retry after a failed write, before
  this release, may have revoked nothing: its commit or token ran into the fragment, and still
  revokes nothing. Run it again. For a live link that works at once: `unshare` still finds the link,
  recorded but not held (*A move cut short*), or held again by the hourly check. A share's ref it
  had deleted from the store, so it finds nothing (`no such share`) until the host takes the share
  back while its ref is on GitHub, which opening its link does (one that answers 200 is not
  revoked); then run `unshare` again. Check that the link answers 404. Nothing else to do: it
  reaches a host by `!upgrade-files`.

**The bridge, on the participants' VMs and your own machines**

- **An admission gate, for a rollout that interrupts no turn** (#996, PR #1060; SPEC §7.4.1,
  §13.1). `zab gate close`, as the bridge's user, closes it, waits for the turns being started,
  and prints the running turns, zab's last activity and the background jobs, read under it; `zab
  gate open` opens it again. It fails unless the running bridge is one that honors the gate,
  which an older release's doesn't. While it is closed the bridge starts no turn: a message stays
  held under a note (⏳ Waiting: zab is being updated on this VM) and runs once the gate opens.
  A bridge keeps a closed gate across its restarts, and opens one older than 5 minutes, so a
  rollout that died never leaves it closed for long.
- **A `!login` sign-in under way counts as busy for `if-idle`** (#1196; SPEC §7.4.1; ORGANIZERS
  §3.5; `workshop/admin/README.md` §2.4). A participant waiting for a sign-in code had no turn,
  no job and no recorded activity, so an `!rollout … if-idle` could stop the bridge in the
  middle of it: "Login failed or cancelled", and `!login` to send again. A sign-in now holds a
  mark that `zab gate close` reads (`"sign_in": true`), and the rollout skips that VM: `not idle
  once the gate closed (a !login sign-in under way)`. A `!login` sent while the gate is closed
  waits for it to open, under the gate's note by DM; if the bridge stops first, the bot says to
  send `!login` again. A sign-in takes as its code only a reply sent after its prompt, by Zulip's
  message IDs (#1223). Nothing of the sign-in is stored.
- **A Claude turn logs the MCP servers not connected when it starts** (#1106; SPEC §9.1). Each
  Claude turn waits up to 30 s for its MCP servers, and restarts them, so one that hangs, such
  as a remote endpoint that stops answering, delayed every turn without a trace. The bridge now
  logs one warning per turn, at the CLI's `system/init`, with how long after the spawn it came
  and each server not connected, by name and state only, the first 20 and then how many more,
  only those shown redacted (#1227): for example `MCP servers not connected at init (30.2 s
  after spawn): lmfdb=pending`. Search the bridge's log for `MCP servers not connected`.
- **A turn that ends as the bridge starts keeps its model, effort and actions** (#1079; SPEC
  §7.8.1). A message caught up at the bridge's start, such as the one that woke a VM, could
  begin a turn that failed at once, as on a model that needs usage credits. Its status then
  read "❌ Failed · 0 actions · model default · effort default". The start's reopen had read
  that turn as finished from the backend while the turn's own events still waited behind it,
  and settled it from that summary, which names no model, effort or action; the events were
  then dropped as late. A turn whose own completion is already queued is now left to it, so
  its status names what it ran with.
- **Codex's model list is read again after 5 minutes, and before a model is refused** (#1061;
  SPEC §7.9, §8.4). The bridge read Codex's model list once per connection to the Codex daemon,
  which can last for days, so a model OpenAI released after the bridge connected was missing
  from `!model`'s answers and refused by `!model <name>` and `!new --model`, though Codex would
  take it. The bridge now reads the list again once its copy is 5 minutes old, the life of
  Codex's own copy, and at once before it refuses a model its copy doesn't list. A failed read
  keeps the last list it had. And `!restart` or `!restart codex` in a channel topic now gets,
  from one bot, that they work in a one-to-one direct message to either bot, rather than
  "Unknown command".
- **`zab share --live` confirms a move by its redirect, whatever its recheck answers** (#1112;
  SPEC §10.7). Someone holding the link could keep its recheck answering 503, its 10 seconds
  taken, so a run waited 45 seconds and said the link still opened the old version, though the
  file server had moved it at the new share's opening (above). The run now looks at the link's
  redirect after any answer but 404, and a redirect to the new share ends it.
- **A share or live link is the answer's link to click** (#1180, #1199; the agents'
  instructions, *Sharing results in Zulip*). On Dec 4 a live-link answer linked the file's name
  to the answer's own snapshot link, which then opened the whole repository snapshot. That link was
  the only one a reader could click: the live link came as a bare URL in bold, which Zulip
  doesn't make clickable (its URL pattern wants a space or one of a few characters before a
  URL, and `*` isn't one; inside the bold, Zulip doesn't look for URLs again). The bridge leaves
  a URL as it is, and a file named in plain text, such as `dash.html`, stays plain, while a file
  name in backticks or a markdown link to its path becomes a link of the answer's own: a Zulip
  upload for an image or a PDF the bridge can upload, else the answer's snapshot link, as for
  any other file. So the instructions now say: give a share or live link as a markdown link
  whose text says what it opens (the file's name, the folder's, or "the shared files" for
  several; for a live link, the path its first run gave its URL: that run's one file or folder,
  or the newest version's listing if it shared several), never a bare URL in bold. Name the
  files in plain text, and label any snapshot link of one as this version in the repository, not
  for sharing. The VMs take the new instructions at this release's rollout (`!rollout`), which
  writes the agents' instructions; an agent of a VM not yet rolled out keeps the old ones. A
  `zab` on your own machine has no such instructions.
- With steering on, the default, a message sent while a Claude turn waits for a background
  command no longer waits for the command to end (#1065). Claude Code 2.1.311 holds a turn open
  until a command it ran in the background ends or reaches its time limit; the bridge now keeps
  the turn's input open for as long as the command runs, so the message is taken in and
  answered by a loop of its own. The turn still shows Working until the command ends, then
  posts all its answers. The agents' instructions say what a background command costs the
  turn, and to run anything longer than a few minutes as a `zab job`.
- `[backends.claude] task_tools = true` sets `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` in Claude's
  turns and side questions, which brings back the task tools, the source of the status
  message's plan, that Claude Code 2.1.311 leaves out of `-p` for current models (#1065). On
  the pinned release it adds the four tools, and a planning turn showed its plan. The switch
  is off by default for now.
- The bridge keeps a small log of each turn's tokens, and `zab status --json` gives the totals of
  the turns that ended in the last hour (part of #1108; SPEC §6.2, §13.1). A row per finished turn
  holds when it ended, whether Claude or Codex ran it, and its input, cache read, cache write and
  output tokens: numbers alone, never anything of a message, an answer, a topic or a model's name,
  and no cost. The store keeps the last 1000 turns at most, and clears those older than a day when
  it next logs a turn or starts. `tokens_last_hour` has, for `claude` and `codex`, the turns
  counted and those sums, a turn's whole usage in the hour it ended; it is absent from an older
  zab. A `!btw` isn't counted, nor a turn whose backend gave no counts, such as a Claude turn that
  a restart of the bridge interrupted, or the first turn of a Codex thread after such a restart. A
  turn that the bridge settles from Claude's own summary, as it opens the session again, now shows
  its tokens in its Done status, as other turns do.
- **`zab status --json` reports the five rollout settings: the defaults the bridge started with,
  what the participant chose over them, and what its config has** (#1163;
  SPEC §13.1's `zab status`). `zab run` records, once every bot has started, the `steer`,
  `multi-party`, `raw-log`, `unmentioned` and `claude-effort` it started with in its store (`kv`,
  key `settings`, with the time): `multi-party` and `unmentioned` from `[bridge]`, `steer` and the
  effort from its Claude backend (the value its Claude backends share, else null), `raw-log` from
  its own environment, where `zab service install` put `ZAB_CLAUDE_RAW_LOG`; a start that fails
  leaves the last ready bridge's. `zab status --json` adds `settings`: `running`, that record,
  and `ready_at`, its time, null until a bridge of this release has been ready; `chosen`, what
  the participant chose on the VM over a default, `unmentioned`, the rule their DM `!unmentioned`
  set for every bot of the VM, which is what they get where it is set and `bridge.multi_party`
  is on, and which a rollout doesn't change; and
  `file`, the five of the config as it is now, `raw-log` from its `service_env`. A null value
  says nothing. It still opens no credential. `workshop/admin/status.py --json` passes them on per
  VM (`settings`), each value of `!rollout`'s shape (`[a-z]{1,16}`) or null, since the VM's owner
  writes them, `ready_at` as a time or null, and null from a zab before 0.2.27; the admin
  server's collector keeps them with each VM's read. `!status` and a rollout's plan compare them
  with the record (the admin bot's entry on #1163).
- **`zab share --live` recovers from three rare failures, and never overwrites a concurrent
  run's update** (#1219; SPEC §10.7; `workshop/files/README.md`, *Live links*):
  - **A failed opening no longer leaves the live link on a withdrawn share.** The files host
    moves the link while the new share is opened, so a run that never got the opening's 200 may
    have moved it all the same. The run withdrew the share and left the live ref on it, so the
    hourly check revoked the share and the link answered Not found until the next successful
    run. Now the run first puts the live ref back on GitHub to the version before, or deletes a
    first run's, only while it still names this run's share, and asks the server to follow it.
    A files host with #1219's server half follows at once; an older one at its next hourly
    check that reaches GitHub, the link leading to the withdrawn version until then. When the
    ref can't be put back, or another run has moved it on since and may put it back to this
    version, or the move's answer was lost and it may land yet, the share is kept and the run
    says so, with its link (after a lost answer, not to be removed before a later run has moved
    the link on); a move that GitHub refused for its lease landed nothing, and its share goes.
  - **A run moves the live ref only from the value it read**, all its tokens or none: a run
    started before another one's update no longer overwrites it.
  - **`zab share --revoke` of a live link stops its current version even while the live recheck
    answers 503** (the hour's listings taken by others). It retried that recheck for all but 3
    of its 45 seconds, leaving the share rechecks one try at most, the oldest version's first.
    It now asks the live recheck alone for 11 seconds, each request within them, the last past
    the token's 10 that the run's own recheck may hold; then each version's recheck, the link's
    current version first, and the live one after them.
  - **A first run's link that the server doesn't hold yet is no longer called revoked by the
    organizers**, with advice to revoke the name. Its token is new, so no one can have revoked
    it: the run follows it as a move not taken yet.
- With `[backends.claude] steer = false`, a Claude turn that a background sub-agent or command
  keeps going now posts every answer it gives, in order, at its end, as it does with steering on
  (#1271). It used to post the first answer alone and drop the answer that came after the
  sub-agent or the command had ended, including the agent's word that a command was stopped at
  its time limit. Such a turn's token count, on its ✅ Done line and in `!session`'s total, now
  covers every loop, where it counted the first alone, so it is higher. Steering is on by default
  and on the workshop VMs, where nothing changes.
- **When a signal kills Claude Code during a turn, the bridge ends the commands it had started**
  (#1276, #1340, #1389; on Linux). Claude Code runs a shell command, in the background or not, in a
  session of its own, which the bridge's stop never reached. After a `!stop` that had to kill a CLI
  that wouldn't exit, or after the kernel's OOM killer took the CLI, such a command ran on, and kept
  the VM busy. The bridge now looks every 2 s of a turn for what Claude Code has started so, on
  threads that its other work doesn't hold up. Once a signal has killed the CLI, it ends what it saw
  and can still verify, and logs what it can't verify, such as a worker whose recorded parent has
  exited. A CLI that exits by itself, on `!stop` too, stops such commands itself, and a bridge
  restart's cgroup cleanup ends them on a VM, as before.
  - Not covered: a command that the bridge hadn't seen before the CLI died, such as one started less
    than about 2 s before; a process that left the CLI's process group but not its session; one that
    left the CLI's processes, as a daemon does, before the bridge saw it; and machines without
    `/proc`, macOS among them.
  - A Claude turn cancelled while its prompt is still being written, as when the bridge's event loop
    shuts down, now freezes Claude Code's process group (SIGSTOP) and drops the rest of the prompt,
    looks once more for what Claude Code started in a session of its own, then kills it, and ends
    what it found and can still verify. A frozen Claude Code never gets the end of its input, so it
    runs neither a prompt cut short nor the cancelled turn's whole prompt.
  - A turn whose Claude Code died while a long prompt was still being written, with a process it had
    started holding its input open, no longer waits for good: the bridge drops the rest of the
    prompt and the turn ends.
- The Lean reaper now recognizes Claude Code as the bridge runs it on a VM, the native installer's
  `~/.local/share/claude/versions/<version>`, whose process name is the version (#1340). Before, a
  Lean server under an agent's own `codex app-server` inside a Claude turn was taken for Codex's and
  could be stopped when idle; that was harmless, since the next Lean call starts it again.
- **`zab share --live` tells a refused move from a lost answer, and withdraws what no link can
  lead to** (#1287; SPEC §10.7). A move GitHub refused outright (two runs past git's own check
  of their leases at once) was taken for a lost answer and its version kept; git's
  `--porcelain` now tells a refusal, `[rejected]` or `[remote rejected]` for every ref, which
  lands nothing, so that version is withdrawn. A failed run that finds its live link gone, a
  `zab share --revoke` meanwhile, withdraws its version too, where it read the link as moved
  by another run and kept it. A failed opening's message no longer says no new version was
  shared: the server may have taken it unseen, and its own URL may open until the server's next
  check of it. A first run whose move's answer was lost names the URL that must lead to a later
  run's version before that version can go.
- **`zab share --revoke` of a live link gives the link's current version the last recheck of
  the hour** (#1287; SPEC §10.7). A files host before #1219's server half spends one of the
  repository's 30 rechecks an hour on each version's recheck, and revokes that version alone.
  With the live recheck at 503 all along and the link's current version refused for its own 10
  seconds (someone else's recheck), `--revoke` went on to the older versions, and with one
  recheck left, an older one took it: the current version, which the link leads to, stayed
  served until the hourly check. The older versions now wait until the current one has
  answered, or has been asked again 10 seconds or more after its first try, and never into
  the last 11 of the 45 seconds, which the current one's requests leave them until each has
  had a try. On a newer host, where any version's recheck revokes them all, that wait can
  delay the revocation: from 34 of the 45 seconds on, the older versions are no longer held
  back, and a current version's request is then capped at it until every older version has had
  its first try. A current version so skipped is asked after them, in the time they leave: none
  where an older version takes all 11 seconds, so that with two current versions (two first
  runs at once, never moved since) the second may go unasked, where before it could be asked
  then. The older versions' first recheck came 14 seconds later than before when the live
  recheck never answered and the current version answered its retry at once, and up to 23 when
  that retry stalled too. These are scheduling cutoffs, as every time budget of `zab share`'s:
  httpx's timeouts bound each operation of a request (connect, read, …), not its whole time, so
  a slow request can run past them.
- The agents' instructions say that only a command Claude starts in the background itself holds
  its turn open until it ends; one that a sub-agent starts is stopped a few seconds after the
  last reply, and Claude isn't told, as Claude Code 2.1.311 was recorded doing (#1291). So a
  sub-agent runs its commands in the foreground, and what must outlast it is a background job.
  SPEC §7.14 says the same. The VMs take the new instructions at the rollout.
- **A turn that loses its sign-in after answering now posts the answer before the `!login`
  line** (#1329; SPEC §4.6). A Claude turn that a background sub-agent or command keeps going,
  or one that a message sent meanwhile extends, can answer and then fail on sign-in in a later
  loop; a Codex turn can fail on sign-in after an agent message. The bridge used to post the
  one line asking for `!login` alone, and the answers stayed in the transcript. It now posts the
  agent's own text so far as any answer, then the line in a message of its own, with steering
  on or off and for both agents. That line then mentions the participant, the turn's one
  mention, as a failed turn's is; there is still no error text and no "turn failed" ping. A
  turn that fails on sign-in before saying anything or changing a file gets the line alone, as
  before.
- `zab service install --keep-codex` (#1350; SPEC §13.3): where the install would restart an
  active Codex daemon, its unit changed in more than the lines a reload takes, or stop one, a
  managed `codex-app-server*.service` it no longer writes, it leaves every Codex daemon's unit as
  it was, unwritten, unremoved and not restarted, installs the other units as usual, and prints
  one line saying so. Otherwise it is the install without the flag, which is unchanged.
  `push_config.py --if-idle` passes it, so that a Codex sub-agent running in the daemon is never
  ended by a rollout of idle VMs.
- `zab status` reads a store with a value edited into it by hand that failed the whole read, and
  `--json` prints no `NaN` or `Infinity` for one (#1351). A TEXT value that isn't UTF-8 made the
  whole read fail (`{"error": "OperationalError"}`), hiding the sessions and running turns: it
  now reads with U+FFFD, and so does a BLOB; a `site:` row that doesn't read gives no topic link;
  an infinite or NaN number reads null, and a turn's `started_at` reads as `ready_at` does (a
  finite time or null). `last_activity` is null only for no activity at all: when the newest is a
  time no number reads, it is absent, and so is `zab gate close`'s `activity`, so that a rollout,
  which reads that as unknown, leaves the VM running, as before. Idle stop's `--in-use` read,
  which runs `zab status --json`, and `zab gate close`, which reads the same, get the same.
- **`zab share` prints no token or commit of GitHub's words, nor of a command cut at its time,
  and its message for a live link gone says both causes, and what not to do** (#1360; SPEC
  §10.7). GitHub's refusal of a live link's move, seen live on #1334, quotes the live ref and
  the commits it found and expected: `[remote rejected] (cannot lock ref
  'refs/zab/live/<name>/<token>': is at … but expected …)`, so the run printed the link's token
  and two versions' commits, each a link's capability, in its output, which its agent may post
  in a topic. It now says git's reason with each run of 32 to 64 hex digits cut. A push cut at
  its time said the whole command, the leases with their tokens and commits among it: it now
  says `the push to GitHub didn't finish (TimeoutError)`, and any other timeout `zab share`
  prints has those digits cut too. A run whose version is withdrawn because the live link's
  refs it tried to move are gone no longer names `zab share --revoke` alone, since another
  run's failed first opening puts them back the same way, and it says what `--revoke` says:
  don't delete the repository before the link answers Not found; to be sure that both
  are gone, or to have them removed at once, ask the organizers. The file server keeps
  serving what it took of a repository deleted first, and a 404 can also be a read of its store
  that failed, so both messages now say "to be sure".
- `zab status` reads a lone surrogate edited by hand into a `kv` string, as JSON's `\ud800`
  escape or as its UTF-8 bytes in a BLOB, as no value (#1370): a `site:` row then gives no topic
  link, and a `settings.running` value reads null. Its UTF-8 bytes in TEXT, which aren't UTF-8,
  give no link either, and read with U+FFFD in a `settings.running` value, as such bytes do
  elsewhere (#1351). Plain `zab status` failed printing such a site, with a traceback, and
  `--json` printed both as `\ud800` escapes, which a strict reader refuses. So `--json` now
  prints strict JSON whatever the store holds: it loads with `json.loads`, holds no `NaN` or
  `Infinity`, and every string in it re-encodes as UTF-8 (SPEC §13.1). Its `chosen` reads the
  rule as the bridge reads it.
- The bridge reads a value of its store that doesn't read, edited in by hand (text that Python's
  JSON parser refuses, or bytes that strict UTF-8, -16 or -32 doesn't decode, a lone
  surrogate's included), as absent when it reads it by its key, and logs it by the key's prefix
  alone (`Stored … unreadable (…): read as absent`), where the read failed, or took a BLOB's
  surrogate bytes as one (#1370). What that parser takes reads as before, `NaN` and `Infinity`
  included, which zab writes for such a float. With
  `bridge.multi_party` on, such a value in place of the rule that the DM `!unmentioned` sets made
  the bridge skip every message in a topic without a mention, `!session` there, and the DM
  `!status` and `!unmentioned`: the default rule (`bridge.unmentioned`) now applies. A stored
  rule that is JSON but no rule, `null` included, is logged too, and the default applies, as
  before (SPEC §6.1).
- **The bridge no longer writes a sign-in error's text to its state database** (#1382; SPEC
  §6.3). When a turn ends, the bridge writes its completion to its state database, `zab.db`,
  before posting it, and keeps it there until the answer is delivered. For a turn that failed
  on sign-in, that included the error's message: Claude's redacted, which leaves an account's
  e-mail and a login URL's code, and Codex's as Codex sent it, a key in it included. SQLite's
  write-ahead log, `zab.db-wal`, kept copies after every such turn, whether its answer went out
  at once or later. The bridge now keeps the failure's kind alone, which is all a retry needs,
  and any other error as the topic shows it: redacted, at most 1000 characters. What is posted
  changes in two cases. Where the answer shows an error whose message isn't text, such as a
  `null` (an answer shows any error but a sign-in failure's), the turn now posts its answer with
  the error shown as `(no message)` and settles, where earlier releases failed its delivery at
  every attempt and left the turn `delivery_pending`. And the error's text is now redacted again
  after its cut to 1000 characters. That matters only for a Zulip API key written as a zuliprc
  line (`key=` and 32 letters and digits), which redaction recognizes only on a line of its own,
  in an error whose first line pads that key with some 960 blanks and goes on past the cut: the
  cut left the key alone on its line, and earlier releases posted it; this one redacts it. A
  `key=` line with other text after the key, within the first 1000 characters, is posted by
  this release as by earlier ones.
- **An answer whose delivery Zulip refused is retried exactly as it was first rendered, and
  every message after it once, mentioning whoever started the turn** (#1385; SPEC §4.8, §6.3).
  A retry (`!status`, Zulip answering again, a restart) rendered the answer again and posted
  the parts past those already sent: a render that came out shorter dropped the rest of the
  answer, one that came out longer posted parts after the diff, the `turn failed` mention or
  the `!login` line, and one that failed kept the turn waiting even when only that line was
  left. The answer is now rendered once and its parts kept until the turn ends; the diff, the
  `@… turn failed` mention and the `!login` line each go out once, in order. Those mentions,
  and a long turn's, now name the person whose message started the turn, not whoever wrote
  last. An answer of nothing but invisible NUL characters and blanks, which Zulip refuses, is
  taken for no answer: "(no final message)", or the `!login` line alone, instead of a turn
  that never finished delivering; a blank part of a longer answer is left out.
- A pending message's row in the bridge's store (`pending_delivery`) that was damaged by hand no
  longer stops its bot from starting, nor keeps delivered messages held (#1427). The row is logged,
  left out and kept as it is: only its own message is not delivered, and is to be sent again.
- A catch-up or peer-context cursor in the store that isn't a message's id reads as absent, and is
  logged (#1427). An `Infinity` there made the bridge drop every message without a log line. A start
  whose catch-up rows don't read is no longer taken for the bot's first, which skipped the messages
  sent while the bridge was down.
- A background job whose command line has bytes that aren't UTF-8 no longer puts its session in
  error when its report turn is due: the report's prompt gives such a byte as an escape
  (`\udcff`) (#1427).
- `Stored … unreadable (…): read as absent` is logged once per key while the bridge runs, not at
  each read, and its JSON log line names the bot whose row it is, if it is one bot's (#1427; SPEC
  §6.1).
- **More sign-in failures ask for `!login`** (#1439; SPEC §8.5, §9.9, §9.10). A Claude turn that
  failed with a sign-in text in a failed result alone, with no API-error message before it, such as
  "Failed to authenticate: OAuth session expired and could not be refreshed" or "Invalid bearer
  token", counted as an ordinary failed turn: the topic showed the error's text under the answer,
  and the state database kept it as shown (#1382). It is now a sign-in failure: the answer, then the
  line asking for `!login`, and the failure's kind alone kept. `!btw` gains the same words. A
  sign-in failure whose text has none of them and that comes with no API-error code, such as
  "Authentication required · Sign in again to continue", is still shown as an `other` error, as
  before: under `!btw` in the topic alone; in a turn, where it comes in a failed result alone or on
  stderr alone, it is also kept as shown. That fixed sentence of the CLI's carries nothing of the
  account.
  A Codex error that forwards an HTTP 401 (`responseStreamConnectionFailed` or
  `httpConnectionFailed` with `httpStatusCode` 401) is now a sign-in failure too, where it was a
  network error. Whether Codex reports an expired sign-in that way is not recorded.
- **Less of a failed turn is kept, and nothing of a sign-in error's text** (#1439; SPEC §4.9, §6.2,
  §6.3, §7.8.1, §8.5, §10.5, §14).
  - Claude's raw log in `content` mode (`ZAB_CLAUDE_RAW_LOG=content`, set by hand) no longer writes
    the text of stderr's lines, of a line that isn't a JSON object, of an API-error message or of a
    failed result: each keeps its shape, as in `meta`, since a sign-in failure's text can hold an
    account's e-mail or a login URL's code.
  - A Codex sign-in error that comes without a turn now posts the sentence asking for `!login`
    instead of its text.
  - A settled turn's `completion:` row in the state database is deleted, where earlier releases set
    it to `null` and kept it for good. The row no longer keeps Codex's own diff of the turn, which
    nothing read and which can show a change to a file the topic's diff hides, such as `.env`.
  - A start deletes what earlier releases left: those rows, an undelivered answer of a detached
    session, which is never retried, and the mark that a settled turn's "Answer delivery is pending"
    note went out.
  - A start no longer sends a detached topic's status message a summary that the edit limit had held
    back. What a user loses: in the rare case where the first summary edit never landed, that
    message keeps its last state, and where the turn's stop had timed out and the turn then ended,
    it still says "Stopped".
  - SPEC §14 now says never to turn on DEBUG for another library's logger on a VM: `websockets` logs
    every frame of the Codex socket at DEBUG, a sign-in error's text included.
- **An answer that comes after "No stop confirmation after 30 seconds." reaches the topic** (#1442;
  SPEC §7.7, §7.8.1). When `!stop` got no confirmation within 30 seconds, the turn's answer could
  still come, and the topic might never show it: where a `!status` or a reconnect of Codex found the
  agent idle first, where Zulip had refused the warning, where the bridge was stopped while it
  posted the answer, or where a Codex turn ended while the bridge was down. It is now posted after
  the warning, with the turn's diff, as any answer is.
  - Where Zulip had refused the warning and a `!status` posts it, that `!status` replies "Error:
    session needs recovery; use !status again": a second one then asks the agent whether the turn
    still runs, where one used to free the session unasked. An answer that comes before the session
    is freed, or the bridge restarts, is posted.
  - If a turn started in a terminal runs by the time of `!status`, the stopped turn's answer is
    posted first.
  - The diff posted with such an answer also names a bot that began to work in the same folder after
    the warning.
  - After `!detach`, a turn whose stop was never confirmed no longer holds one of the bot's
    `max_concurrent_turns`.
- **A turn that changed files and then lost its sign-in now shows what it changed** (#1442; SPEC
  §4.6, §6.3). Such a turn posted its answer, then the line asking for `!login`, and never its diff.
  The diff message now comes between the two, or before the line alone when the turn had no answer.
  And where a restart had begun to deliver the answer before the failure was known, the line, which
  could be missing, now follows it.
- When Zulip refused the "(no final message)" or `!login` line of a turn that a reopened session
  reported without an answer, and the answer came after all, the answer is posted (#1442; SPEC
  §7.4). Before, only that line was.
- A message that waits for a free slot, while the bridge takes up a turn that runs in a terminal on
  its topic's session, no longer costs the bot one of its `max_concurrent_turns` until the next
  restart (#1442; SPEC §7.10). The turn could also run beside as many others as the setting allows.
- When Zulip refuses a turn's diff message, the line in its place now reads "This turn's diff could
  not be posted. !diff shows the changes since the session started." (#1442; SPEC §4.6). It said "No
  diff available for this turn.", which now says only that the message could not be made.
- **`!approve`, `!approve-session` and `!deny` are gone** (#1520; SPEC §7.6), with the reactions 👍,
  🔁 and 👎 on an approval message: neither agent asks through Zulip any more, and the bridge
  answers each of the three as an unknown command. A request that an earlier release left open
  counts as answered elsewhere from the first start on; its message in the topic stays as it was.
- **Codex can no longer be set to ask before it runs commands** (#1520; SPEC §7.6). `never` is now
  the one approval policy zab sends Codex, as it always was on the workshops' VMs
  (`push_config.py`) and for `zab init`'s configs. **Before you upgrade your own machine,** look
  for `approval` under `[backends.codex]` in `config.toml`, and under a project's
  `backend_defaults` for Codex: with `on-request`, `untrusted` or an empty value, write
  `approval = "never"`, or take the setting out. If you don't, the bridge and its Claude bot start
  as before, but a new Codex topic starts no session: a line in it says why, and that
  `!new --approval never` starts one. The journal and `zab doctor` name the key.
  - A Codex session that was set to ask, or to an empty value, by the config or by
    `!new --approval`, isn't run without asking either: its next message starts nothing, and the
    line in the topic says how to go on. Its conversation goes on only in a terminal (`!session`
    shows how).
  - What Codex asks all the same, in a turn begun before the upgrade, is declined, with a line in
    the topic and in the journal.
  - `answer_external_approvals` does nothing now, and may stay in the config. A turn started in a
    terminal asks there, and no longer in Zulip.
  - Claude's permission modes are unchanged.
- **A session that can't go on says why** in its topic, where it said `SessionRefused; use !status
  to retry`: also when Codex's thread is loaded by another client, such as a terminal's `codex`
  (SPEC §5.5).
- **A Codex turn that fails on a spend limit is a usage limit** (#1521; SPEC §7.9, §8.5). Codex
  0.177.3, the pin since 0.2.26, has three error codes that 0.169.1 didn't, for a spend limit
  reached on an API key, a project or an organization (`apiKeySpendLimitExceeded`,
  `projectSpendLimitExceeded`, `organizationSpendLimitExceeded`). The bridge took them for
  errors it didn't know: the failed turn's note read `other: ` and Codex's message. It now says
  that a usage limit was reached, what to do, and Codex's message, as for Codex's other limits
  (the entry for #1565 has the words); the bridge adds no reset time to either, and Codex's error
  carries none. 0.177.3's fourth
  new code, `bioPolicy`, a policy's refusal, stays `other`, as `cyberPolicy` is: its note is
  Codex's message. Every error code of the pinned Codex schema now has its kind named in the
  backend, and a test fails on a schema that adds one, so that the next pin move decides each.
  A code that no committed schema names is `other`, also one whose name starts as the network
  errors' do, which made it `network` before; an object variant that forwards an HTTP 401 is
  still a sign-in failure, whatever its name.
- **`!model`, `!effort` and `!session` name the default for new topics wherever a topic's value
  differs from it** (#1529, #1588; SPEC §7.9). After a change of default, an older topic answered
  with its own value and nothing else, or with `(default)` after it, which read as if new topics got
  it too. It now answers
  ``model: `gpt-6.2-astra` (the default for new topics is `gpt-6.3-astra`)``, and so does a topic
  where somebody set another value, where a terminal changed Codex's, or where the agent refused the
  configured default when the session began. The reply to a command that sets or clears a value
  (`!model X`, `!model ""`, `!effort X`, `!effort ""`) gives the value without the note.
  - A topic on the default answers as before, and so does one where the config names no default, or
    where a project's `backend_defaults` names the field for that agent.
  - Codex keeps a thread's model; Claude's turns, with no model set, run on Claude Code's own
    default, so there the answer names that. For a stored Claude model the note needs two full
    names: where the configured one is an alias, such as `opus`, or the topic's is one that no turn
    or check has resolved since the bridge started, the bridge can't tell whether they are the same
    model, and gives the topic's alone.
  - Nothing else changes: the stored settings, what turns run on and the status line.
- `!queue clear` with two or more spaces between its words clears the topic's queue, as the bots'
  other commands read their words; it answered `Unknown command; use !help.` (#1533).
- `!stop NAME`, `!stop jobs`, `!file PATH` and `!attach ID` take a tab, a no-break space or a
  line break after their verb, as `!queue clear`, `!model`, `!login cancel` and the bridge's
  other commands do; they answered `Unknown command; use !help.` (#1543). `!new` read its
  options only after a space or a line break: after a tab or a no-break space it started a
  session with none of them, and sent the whole command to the agent as the prompt.
- The options of `!new` and `!fork` are separated by any white space, a no-break space
  included, as a command's verb already was (#1560; SPEC §4.6). Between them only a space, a tab
  or a line break counted: with a no-break space before the prompt, `!new --effort high` took
  the prompt's first word into the effort, and `!fork --name` with one after it named the fork
  `--name …`.
  What changes for a value that holds such a space: it now needs quotes, as one with a plain
  space does. A prompt is sent as typed.
- A failed Codex turn whose answer was cut off, and cut off again at each of Codex's retries, now
  says to send the message again in a minute, as any network error does, and so does a failed
  `!btw` (#1565; SPEC §8.5): it said `other: stream disconnected before completion: …`.
- **A failed Claude turn whose result has no text is read from the API error's text** (#1565; SPEC
  §7.9, §9.4), and so is a failed `!btw`. An empty result hid that text: a busy service could read
  as "Usage limit reached", and a lost sign-in without its code as `other`, with no `!login` line.
  The note now shows the text in place of `claude exited without a result` or `claude reported …`.
- **Two failures no longer get the advice of another kind** (#1565). Claude Code's "Usage credits
  required for 1M context" is no usage limit: the note is `other: ` and that sentence, which says
  what to do. And where a failure's own text reports a usage limit or a full context window,
  "overloaded" or a limit on Claude Code's stderr no longer changes the advice.
- **A failed Claude turn no longer asks for `!login` for nothing in these cases** (#1565). The last
  user text, which the note shows after `claude reported …`, is no longer read as the error: one
  that said "401 Unauthorized" was. In a failed `!btw` too, an API error is over once Claude has
  answered after it, so that a later failure with no text of its own isn't read as that one; and a
  later API error with only a code no longer keeps the earlier one's text.
- A failed `!btw` to Claude asks for `!login` where its last result failed on a lost sign-in and the
  model answered after it (#1565; SPEC §9.10): it said `Claude couldn't answer (other): ` and the
  result's text.
- A turn that fails on a model that needs usage credits says how to pick another also where Claude
  Code's result is blank and its sentence is in the error's message alone (#1565; SPEC §7.9).
- A failed turn whose error has a blank message says `other: (no message)`, or `sandbox: (no
  message)`, where nothing stood after the colon (#1565; SPEC §7.9). A failed `!btw` to Codex gives
  the turn's status there.
- A turn whose Claude process ends without a result no longer gives Claude Code's warning of a model
  newer than itself as the reason, and one ended by a signal, for want of memory say, reads `claude
  was killed by signal 9 without a result` (#1565; SPEC §9.4): it said `exited with code -9`.
- An HTTP credential is redacted in what the bridge posts, whatever its form (#1565; SPEC §11.6):
  what follows `Bearer`, as in `Authorization: Bearer [redacted token]`, and what follows `Basic`
  after `Authorization`. Only credentials with a form of their own were, such as `sk-…` or
  `ghp_…`. One of fewer than 20 characters, or all in lower case, stays, and so does
  `$TOKEN` in its place.
- **A failed turn tells the participant what to do** (#1565; SPEC §7.9), for the three kinds of
  error where they can do something, for Claude and Codex alike. The bridge's note was the kind
  and the message, `usage_limit: …`; it is now advice, then "The error: " and the same message:
  - a usage limit, spend limits included: "Usage limit reached. Send your message again once the
    limit resets or is raised. If it applies to one model only, another may work (!model). !usage
    shows the limits the agent reports."
  - a full context window: "The conversation doesn't fit in the model's context window. Start a new
    topic; if the agent still answers here, send !handover first, to have it write down where the
    work stands."
  - a network error: "This looks like a network error, or an error at the model's service. Send
    your message again in a minute."

  The other kinds' lines are unchanged. The bridge adds no reset time; where the agent's message
  names one, it is shown. A failed `!btw` gives the same words after "Claude couldn't answer. " or
  "Codex couldn't answer. ".
- **An overloaded service is no longer called a usage limit** (#1565; SPEC §8.5, §9.4): Claude's
  "Overloaded", "(not your usage limit)" and "experiencing high load" are network errors, as are
  Codex's `serverOverloaded` and `internalServerError`, which were `other`. And a failed `!btw` to
  Claude reads the error's code, as a turn does: a spend limit is a usage limit there too, and a
  failure with a sign-in code asks for `!login` whatever its text.

  **Upgrade note:** the lines participants read after a failed turn change with this release. A
  script that looks for `usage_limit: `, `context_window: `, `network: ` or `couldn't answer
  (network)` in the bots' messages no longer finds them.
- **A project whose `backend_defaults` clear the model or the effort for Claude** starts its topics
  on Claude Code's own (#1588). Where that left neither of the two set, they got the backend's
  configured ones.
- **Claude: a topic with no effort set keeps none after a restart** (#1588; SPEC §7.9). In a topic
  whose effort isn't set (`!effort ""`, a model that took no effort, or a topic begun before the
  config named one), each reopen of the session, as at a restart of the bridge, took the
  configured effort and stored it: `!effort` answered ``effort: `default` `` before and
  ``effort: `medium` `` after, and the topic's turns, which had run on Claude Code's own default,
  ran at `medium`. Such a topic now stays on Claude Code's own default until an `!effort`, as its
  model has since 0.2.22. A topic that a restart on an older release gave the configured effort
  keeps it: the bridge can't tell it from one set there, and `@claude !effort ""` clears it. A new
  topic starts at the configured effort as before, and a topic with an effort set keeps it.
  Codex's sessions are unchanged.
- **`!model ""` and `!effort ""` take effect at the topic's next turn, and are kept across a
  restart until then** (#1588; SPEC §7.9). In a Claude topic that had run a turn, `!model ""`
  answered the agent's own model, and every later turn went on with the one before: without
  `--model`, Claude Code resumes a conversation on the model it was saved with. In a Codex topic
  the reset was lost when the bridge restarted before the next turn, as when an idle VM stops.
  The bridge now marks a reset in the topic's stored settings until a turn has run on it, and
  asks Claude Code for `--model default` meanwhile, which passes over a `model` in the
  participant's own Claude settings. A topic reset on an older release has no mark and stays as it
  is: send `!model ""` there again.
- **`!model` and `!effort` in a Codex topic name what its turns run on** (#1588) also after a
  change and a turn, where they could name the model the thread had before, and after a VM's
  restart, before the next turn.
- The bridge no longer resumes a Codex thread again after Codex answered "Server overloaded" (#1592;
  SPEC §8.2). It checks that no other client, such as a terminal's `codex`, holds the thread, and
  then resumes it; the resume was sent again up to four times, seconds after that check, and would
  have attached the topic to a thread another client loaded meanwhile. So while Codex is
  overloaded, the first message of a topic after its VM wakes can fail sooner than before, with
  `RpcError; use !status to retry.`. After a restart of the bridge alone, a topic whose thread
  Codex still holds can fail to reopen, and its next message then gets `This session needs
  recovery; use !status to retry.` In both cases the message stays held, and `!status` runs it.
- **`zab share --days N`: a share link that ends by itself** (#1595; SPEC §10.7, *For a time*).
  When the participant asks for a time limit, the agent runs `zab share --days N PATH…`, 1 to
  3650: the share's commit carries `Days: N` beside its nonce, the link is given with its end,
  `It keeps working for N days, until <UTC time>, after this VM ends too, then ends by itself`,
  and `zab share --list` shows `, made for N days` after its date, never an end, which is the
  files host's to keep (#1600), or, for a share made on another VM, that a limit, if any, isn't
  known there. Without `--days`, a share link keeps working until it is revoked, as before.
  `--live` with `--days` is refused: a live link
  has no limit. **Update the files host first:** `zab share --days` gives its link only when
  the share's first opening carries the share's end as `Expires`, which a files host before
  this release never sends, since it would serve the share until it is revoked; against one, the
  share is withdrawn and the run says to share without `--days` only if the participant
  agrees. The agents' instructions (from
  the next `!rollout`), the quickstart and "Start here" (new sandboxes) say that a share link
  opens until it is revoked, or for the time asked for.
- **An answer's link now opens only the files that answer and its diff link (an HTML or
  Markdown page outside the repository's root with its folder). Links posted before keep
  opening their whole snapshot until their 30 days end** (part of #1596; SPEC §10.7, §11.3;
  `workshop/files/README.md`, *An answer's link ends*). The turn's snapshot holds, of what it
  held before (the same denylist and caps), only what the answer and its diff link: a linked
  file, the files of a linked folder, and for a linked `.html`, `.htm`, `.md` or `.markdown`
  file the rest of its folder, which a page at the repository's root doesn't bring; the root
  itself brings nothing. The snapshot's root then lists those alone, and any other file of the
  repository under the same commit answers `Not found`. The push to GitHub carries only those
  files, and an answer that links none still pushes nothing. The commit's message carries a
  `Nonce:` line, 256 random bits as a share's, so that no one who has the files can compute the
  link. The files host doesn't change. The quickstart, "Start here" (new sandboxes) and the
  agents' instructions (from the next `!rollout`) say so; the instructions ask for a page with
  files of its own in a folder of its own, and a page at the root self-contained.
- **An agent can now revoke an answer's link, `zab share --revoke <link>`, or all of a repository's,
  `zab share --revoke-answers`** (#1596, #1606; SPEC §10.7; `workshop/files/README.md`, *Share
  links*). The tool deletes every turn ref at the link's commit on GitHub, in one atomic push, and
  in the checkout, each only while it is at the commit revoked. Then it asks the files host, once,
  for a fetch, which drops the refs deleted. It says what it revoked, the answer's date and its
  first files, or "every answer of this repository so far", and that the host stops serving them at
  its next fetch of the repository; never whether a link still opens, which the host's answer can't
  tell. Another answer's link to the same file keeps working. Answers' links made before this
  release are revoked the same way. The agents' instructions (from the next `!rollout`), the
  quickstart and "Start here" (new sandboxes) say so, and the last two now say that a link opens the
  files changed during that turn, those its list of changes leaves out too.
  - The same command run again finds nothing on GitHub and exits 2, and asks the files host for one
    more fetch, in case the first run's failed. Where the host refuses it (a 503: it is busy, or
    can't read its record of revocations), the run says to run the command again in a few minutes.
  - An answer whose posting is retried doesn't push its snapshot again when GitHub doesn't have it:
    it was revoked, perhaps from another VM, or it never arrived, and the VM can't tell which. The
    answer then gets the links it has without the files host. On the VM that ran the revocation, a
    retry makes a new snapshot, with a new link.
- **`zab share --revoke` says what became of a share or a live link when an answer is lost** (#1606,
  #1600, #1599, #1386; SPEC §10.7). No configuration changes, and the files host doesn't need an
  update for it.
  - When the deletion's push fails or its answer is lost, the run looks on GitHub again, for a share
    by its commit and for a live link by its token: with the refs gone it goes on as after any
    revocation, where it said `weren't revoked` and didn't ask the files host to fetch. When GitHub
    can't be read either, it says that the links `may not be revoked`, and to run the same command
    again.
  - When the files host could check nothing and the link answers `Not found` all the same, the run
    says that the link doesn't open now but may again, and not to delete the repository yet. It said
    `the link no longer opens`.
  - Where a live link is found gone during an update, the message gives the link to look at, and
    says that the version withdrawn stops at a later check of the files host than the link may.
  - Links of a repository whose name is 40 hexadecimal digits are revoked, and its live links
    confirmed; the name was taken for the commit. The files host is asked under the checkout's
    repository name as well as the link's, when they differ.
- **A snapshot and a share are dated by the VM's clock,** never by a `GIT_COMMITTER_DATE` in the
  environment (#1606). Their nonce is no longer on git's command line, which another user of the
  machine could read. A share that names more paths than its commit's message can hold (128 KiB) is
  refused in words. `zab share --list` says `(no usable date)` for a share whose commit, made by
  hand, has a date git can't read, where it showed `%cI` or a date in 1970.
- A Codex thread that the bridge has loaded for a message, and that closes again before the bridge's
  last look at it, just before the message is sent, no longer gets that message (#1626; SPEC §5.5,
  §8.6). A close noted while the bridge loaded the thread for that message was forgotten: a
  terminal's `codex` could have loaded the thread since, and the turn then ran in that terminal's
  environment. The topic now says `Codex closed this session's thread before your message went in;
  use !status to retry.`, the message stays held, and `!status` runs it, or refuses the thread if a
  terminal holds it. A close noted before the bridge has handled Codex's answer to the load is still
  taken for an earlier load's, and one noted after that last look comes too late, both as before.
- Before the bridge sends a turn or a `!btw` to Codex again after "Server overloaded", it checks
  again what the pause could have changed (#1626; SPEC §5.5, §8.2, §8.10). If Codex closed a turn's
  thread in the pause, which a terminal's `codex` could have loaded since in its own environment,
  the turn isn't sent again: the topic says `RpcError; use !status to retry.`, and the message stays
  held. A `!btw` checks again that the agent's MCP servers are off for it.
- An `!attach` that Codex refuses while it closes the thread no longer leaves the bridge trusting
  the thread's next load, whoever made it (#1626; SPEC §5.5).
- A session that fails to reopen because Codex is closing its thread no longer keeps the stored
  record of the bridge's earlier load (#1646; SPEC §5.5). After another restart of the bridge, a
  thread that a terminal's `codex` had loaded meanwhile was resumed on that record; it is now
  refused, as any thread another client holds.
- `!stop` with no turn of the topic running leaves alone the sub-agents of a turn that a terminal
  starts while the bridge looks for sub-agents to stop (#1626; SPEC §8.4).
- What it costs that a thread isn't resumed again after "Server overloaded" (#1592): after a restart
  of the bridge alone, one "overloaded" answer to the reopen of a detached session whose turn still
  runs leaves that turn recorded as running. No message is lost, but its VM isn't stopped when idle
  until the bridge next connects to Codex, or restarts, and reads how the turn ended (#1626; SPEC
  §7.8.1).
- A Claude session whose settings in the bridge's store are no longer a JSON object, which takes a
  hand edit, doesn't stop the bridge, every bot of the VM, from starting any more (#1628; SPEC
  §6.1). That session alone needs recovery, and its messages are held; `!detach`, then a mention,
  starts a new one. Nor does a session so damaged, Claude's or Codex's, that was detached while its
  turn ran end its bot's recovery at each start.
- An answer that holds half of a surrogate pair, such as an emoji that a tool cut in two, is posted,
  with `�` in the half's place (#1628; SPEC §4.10). It was never posted, and each `!status` failed
  as the turn's end had. The same goes for the status or a diff that quotes such text.
- **The topic of a session whose stored settings can't be read names the way out** (#1628). It takes
  a hand edit of the bridge's store. The topic, and `!status` there, said to use `!status`, which
  fails each time on such a session. They say now that `!detach`, then a mention, starts a new
  session. And a task of the bridge's that failed, such as a bot's recovery or, on a full disk, the
  one that reads its messages, no longer keeps the bridge from closing its bots and agents in order
  when it stops: the journal has `A task had failed before the stop (<task>: <error>)`.
- The journal has no `Future exception was never retrieved … BackendUnavailable` any more when the
  Codex daemon goes away while a request is being sent (#1646): it named no fault.
- A value in the bridge's store that is JSON of another shape than its readers take, such as a list
  where an object belongs, reads as absent and is logged once (#1628). No read changes it; the
  bridge replaces or deletes it where it would a good one. Before, it failed its reader: such a
  `completion` of a turn whose answer was still to come stopped the bridge, every bot of the VM,
  from starting, and a message delivered already stayed held beside such a record of whom it
  addressed. Now that turn's answer comes from the agent's own record of the turn, or, without
  one, as for Claude after a restart, the turn shows as interrupted.
- The report of a background job whose command line has a byte that isn't UTF-8, stored by 0.2.26
  or earlier and still waiting at the upgrade, is delivered, with the byte as an escape (`\udcff`)
  (#1628). Such a report that waited as a note no longer fails each turn of a Claude session.
- A stored rule for messages without a mention that isn't a rule is logged as any other such value,
  once while the bridge runs, not at each read (#1628).
- A `!model`, `!effort` or `!stop` that waits behind a message whose turn can't start is told what
  frees it (#1646; SPEC §7.3), as is the topic at each failed start: "If a turn still can't start,
  !queue clear drops every message held here, and the held commands then run." These lines named
  `!status` alone, which can fail each time.
- A `!stop` sent right after a message, as its topic's session was being reopened after a restart
  of the bridge, stops that message's turn (#1646; SPEC §7.8.1). It could be answered "No
  turn is running", and the turn then ran to its end. `!model` and `!effort` sent so now also
  apply after that turn has begun, as they do when they come before the reopen starts.
- Codex topics recover after a restart of the bridge alone (#1646; SPEC §7.8.1, §8.4, §8.6). About
  a minute after such a restart, as a rollout that keeps the Codex daemon makes, Codex closes
  the threads left idle and refuses to resume them meanwhile, and their topics stayed in `error`
  until someone sent `!status`. Such a topic now opens at once, and its next message waits until
  Codex has closed the thread, 30 s at most, then runs. If the thread hasn't closed by then, the
  message is held and the topic says to send `!status`. A `!fork` doesn't wait: before Codex has
  closed the thread it is refused, as for a thread that another client holds; send it again a
  minute later.
- `!status` in a topic that still can't be reopened says what to do: `⚠️ Error: RpcError; use
  !status to retry` (#1646).
- `Detached turn recovery failed (…)` in the log gives the request, the code and Codex's message,
  as `Session recovery failed: …` does (#1646).
- After a restart of the bridge alone, a Codex thread that Codex was closing, and whose session
  couldn't be opened from its history either, could be resumed by `!status` though a terminal's
  `codex` had loaded it meanwhile, in that terminal's environment. It is now refused, as any thread
  another client holds (#1646; SPEC §5.5, §8.6).
- The log's `Waited … s for thread … to close` lines are exact (#1646; SPEC §14): none for a thread
  that had closed before the message came, and a turn and a `!btw` that wait together no longer say
  `closed` where the wait was given up.
- The line that refuses a Codex thread another client holds names `!fork` too: once the thread is
  let go, send the `!fork` again (#1646).
- The log says why a Codex session failed to reopen (#1646; SPEC §14). `Session recovery failed: …`
  and `Status refresh failed: …` gave only `RpcError`; they now give the request, the error's code
  and Codex's message, redacted and cut, as in `RpcError method=thread/resume code=-32600: …`.
- Each `!model`, `!effort` or `!stop` sent to a session that needs recovery is answered with
  `This session needs recovery; use !status to retry.` (#1646; SPEC §7.3, §7.8.1). Only the first
  one was, and the next ones got ⏳ and no answer. The line moves below the newest command, the
  earlier one is struck out, and `!status` runs the commands that wait once it reopens the session.
- **`zab service uninstall` names what it leaves** (#1648). Where something that zab didn't write
  stands under one of its units' names, someone's own file, a FIFO or a link to `/dev/null`, it is
  left as before, and a unit of that name that runs may run on: the Codex daemon's does, and the
  bridge's until systemd's watchdog ends it, within 5 minutes (a file that keeps `Type=notify`,
  `WatchdogSec=` or `NotifyAccess=`, as a copy of zab's own does, lets it run on). The uninstall
  said nothing of it. Now it prints a line for each, `zab.service left: not a
  unit file zab wrote; its unit, if running, may run on; to stop it: systemctl --user stop
  zab.service`, and still exits 0. The row of `push_config.py --uninstall` (`!uninstall`) shows the
  line as a note. A VM on an older release prints none: its row is still a bare `ok`, but for the
  sentinel's own note, and `!status` shows whether its bridge runs.
- **`!restart codex` finds the Codex daemon beside a unit it can't read** (#1648). One unreadable
  unit file, such as `codex-app-server-9.service`, made it answer that the VM has no Codex daemon
  that zab manages. It now restarts the others, and its reply says that a unit's file can't be read
  and that a daemon of that unit was not restarted.
- **`zab doctor --service-env` takes its environment only from a `zab.service` that `zab service
  install` would manage** (#1648): a regular file with one link that begins with zab's marker, read
  without following a link. A linked unit's `Environment=` lines, `PATH` among them, applied
  before, also in a rollout whose install had just refused that unit, and a FIFO hung the doctor.
  Now it runs no check and fails with `zab.service is linked or not zab's: not read, no other
  check was run`, which a rollout's row shows after the install's own refusal.
- **`zab service install` writes each unit through a new file** (#1648). A link left under its
  temporary name (`zab.tmp`, in the units' directory) was written through and then became the unit.
- **`!restart codex` on a VM without a Codex daemon of zab's** (#1648) answers `Nothing was
  restarted: this VM has no Codex daemon that zab manages.` It said the VM had none, untrue where
  the daemon's unit is linked or isn't zab's.
- **A Claude topic keeps the approval mode it began with, also when its project clears it**
  (#1704; SPEC §7.2). Where a project's `backend_defaults`, or `!new --approval ""`, clear the
  mode, the topic runs in Claude Code's own default one. The bridge put the configured mode, such
  as `bypassPermissions`, back in when it restarted and at an `!attach`, and from the first turn
  where no model or effort was configured, so that the agent could do more without asking than the
  project's configuration says. A topic to which an older release already gave the configured mode
  keeps it: `!session` shows a topic's mode, and a new topic gets the project's. A mode configured
  later is for new topics, also where older ones have none.
- `!attach` shows the last message a person sent, and its list the first one, for a Claude session.
  Where the session's last loop was started by a background task's notification, the recap showed
  Claude Code's own record of it, `<task-notification>…` (#1772).
- **`!attach` lists the project's detached sessions, wherever they ran** (#1777; SPEC §8.7). Without
  an ID it listed only those of the project's checkout: none where each topic has a worktree of its
  own, as on the workshops' VMs. Now it lists this bot's own detached sessions too, the ten most
  recent in all. Whoever can read the channel sees the list, with each session's first message: so
  in a public channel, or one with other people, it has only sessions from that channel's topics,
  and no longer a terminal's in the checkout, unless a topic there had it. A session that a topic
  still has, which `!attach ID` refuses, isn't listed any more, nor one that another bot detached,
  nor one whose worktree is gone.
- The bridge's start no longer reads the whole `kv` table of its store twice for each session
  (#1784). It did so to find the messages taken in and not yet handed to a session, and the time
  grew with the square of the VM's history: a fraction of a second with a few hundred sessions,
  about 45 s on the test VM with 4,630. Those messages are now found by the table's index, for
  all the sessions at once: in one read as the start confirms its cards, made again after each card
  confirmed, and in one as it makes the sessions ready. On a made-up store of the test VM's size,
  with no such message, the two bots' starts went from 14 s to 0.5 s. The two reads that the bridge
  makes as a session's turn takes in messages, before it deletes old peer context, use the index
  too. What is delivered, and in what order, is as before.

**Workshop scripts and the admin bot**

- **`!rollout … if-idle` rolls out only the VMs nobody is using** (#996, PR #1059; ORGANIZERS §3.5;
  `workshop/admin/README.md` §2.4), through `push_config.py --if-idle 10`: no turn, job or login
  open, no message or turn for 10 minutes, a load under 0.5 and no other run's hold, read by
  `idle_stop.py --in-use`, which the run sends. Then it closes the VM's admission gate (above),
  reads the turns under it again, and only then stops the bridge and installs; it opens the gate and
  starts the bridge again however the row ends, at a deadline's SIGTERM too. Any other VM is
  skipped, unchanged (`skipped: not idle (1 turn(s) running)`), and so is one before 0.2.27, which
  has no gate (`skipped: no admission gate (zab < 0.2.27)`), or one whose running bridge is older
  than its zab. The service step starts the bridge it stopped once, with no restart after, and a
  timer set on the VM before the stop starts it within the hour should the run be killed in between.
  A skip isn't a failure: the plan ends `✅` when no row failed, and a rollout of `all` records its
  release for the fleet, which `!adopt-spare` gives, while the rows skipped keep their old release
  until another rollout reaches them. The settings it changed stay not confirmed, since it may have
  skipped a row, so the next plan never reads them as no change. It never restarts a Codex daemon,
  where a sub-agent may still run (#1350): it doesn't go with `restart-codex`, and it skips a VM
  whose Codex the release would move, or whose daemon's unit the install would change (`its Codex
  daemon's unit would change (…): …`, after a changed `raw-log`, say), where that can be read before
  anything is installed. Where it shows only at the install, the release's own `zab service install
  --keep-codex` leaves the daemon's unit as it was, and the row reads `ok`, with `note: codex daemon
  kept: the bridge is on the new release, but its Codex daemon runs on under its old unit, …`: roll
  such a VM out without `if-idle` at a break. A release whose install has no `--keep-codex`, any
  before 0.2.27, is refused before a VM is started. By hand, `push_config.py --if-idle` refuses a
  `--codex-binary` other than the default, whose Codex its check doesn't read. A restart timer the
  run can't remove once it has started the bridge is a note on the row: it would start the bridge
  within the hour, after a stop made meanwhile (#1203). `if-idle` becomes a reserved slug: a roster
  row named so must be renamed before the upgrade (ORGANIZERS §3.1).
- **`idle_stop.py --in-use` also reports the load and the idle-stop hold** (#996, PR #1058), for
  `idle_stop.not_idle`: a VM's use read over its last N minutes rather than since its boot,
  with its 5-minute load and another rollout's or final sync's hold, toward rolling out idle VMs
  alone. `--start-stopped`'s reading (`in_use`) is unchanged.
- **One agent-CLI step at a time on a VM, no version in use pruned, and a rollback that keeps
  the Codex package its daemon still runs** (#1072, #1228; ORGANIZERS §3.5,
  `workshop/admin/README.md` §2.4). `agent_clis.py`, a rollout's step that brings Codex and
  Claude Code to the release's pins, goes on to its 720 s bound when a deadline or a cancel
  stops the rollout's `push_config.py`. A second rollout's step meanwhile could read the first's
  switch as its previous version, and remove the version before it, the copy a rollback
  relinks. Every step now holds a lock in agent's state directory from its look at the links to
  its last removal, and one that can't take it within two minutes changes nothing and fails the
  row, `another agent_clis.py run holds …`: send it again once 12 minutes have passed since the
  earlier rollout was cut off, which allows for a `--version` check that hangs to its 60 s
  limit. A step waiting for another's lock takes it within its two minutes, never a poll later
  (#1228). A rollback's step at the VM's own pins waits too, where it said `current` while the
  cut-off step went on to switch. It never removes a version that a process of agent's still
  executes, as a Codex daemon not restarted may. Nor does a rollback replace the Codex package
  its daemon still runs (#1228): a rollout cut off before its service install left the daemon
  on the old package, its link switched to the new one; the rollback's step then downloaded the
  old version again and replaced its directory, removing the tree the daemon ran from, which
  `zab service install`, the unit unchanged, didn't restart. A package directory at the pin that
  a running program uses now stays and is linked again, where it holds the release's package as
  checked; otherwise the row fails, nothing changed, and its note says to close any other Codex
  client that runs from that directory, such as an editor's app-server (#1232).
- **A `restart-codex` plan's dry run says what its apply would do** (#1051). The dry run
  doesn't connect to the VMs, and its answer to `zab status --json` wasn't JSON, so every row of
  a `!rollout … restart-codex` plan noted `codex daemon NOT restarted: zab status unreadable;
  rerun later`, which the runbook says to rerun for. It now answers as an idle VM does, and
  each row notes `codex daemon: would restart (if no Codex turn runs)`, the restart named
  among its steps. The apply's notes are unchanged. A `lean-reclaim apply` dry run, which
  reads the same status, now names its steps too.
- A `!retire` that stops after uninstalling a row's bridge suggests putting the row back with
  a `!rollout` at the row's own release, that of its last rollout or `!adopt-spare`, which the
  ledger now keeps per row. It named the fleet's last release, whose plan a canary's own
  settings could refuse, and which would have moved the canary back (#1221).
- `!adopt-spare`'s plan refuses a wheel whose `zab/pins.py` push_config refuses, before the spare is
  retagged (#1218).
- **A VM named by its instance is reached at the address EC2 shows for it now, its host key pinned
  under the instance ID** (#917): `push_config.py` (and its `--start-stopped`), `status.py`,
  `scan_hosts.py`, `trust_fix.py`, `final_sync.py`, `collect_exports.py`, `provision_repos.py`,
  `join_server.py` and `grow_disk.py` read the address of a row with an `instance` from EC2 before
  connecting (`--region` and `--scope-tag`, which the admin bot now passes to each), never keep it
  across runs, read it again for a VM that wasn't running at the first read, and refuse a VM tagged
  as another participant. SSH pins the key with `HostKeyAlias=<instance>` and `CheckHostIP=no`, so
  that an address AWS gives another VM can never meet this one's key. A row without an `instance` is
  reached at its `ip`, its Elastic IP, as before, and needs no EC2 read. Two rows named by their
  instances that kept one former address are no longer a roster error; a row without one that shares
  it still is. No two rows may reach one VM, one by its instance and the other at an address EC2
  shows on it: with any `instance` in the roster, every script that connects reads EC2 for every row
  it takes and refuses both rows (`… is also <slug>'s in the roster: fix the roster`),
  `--start-stopped` neither starts nor works on that VM, and `!status` shows both `unreachable`, a
  stopped VM included. A row whose VM can't be told (EC2's read failed or not made, or, for a row
  named by its address, its VM in another region, not of the scope, or another participant's) is
  refused the same way, never reached at a stored address; a roster that names no VM by its instance
  runs as before, but for `--start-stopped`, which refuses a VM two rows reach at two Elastic IPs
  ("One VM, one row", workshop/admin/README.md §4). `scan_hosts.py` records a VM named by its
  instance under that instance, and `scan_hosts.py --rekey` names each row's VM by its instance, the
  key pinned at its Elastic IP copied under the instance, with no new trust, never over a pin the
  VM's console fingerprints contradict, nor for a row changed in the roster, or a pin changed in
  `known_hosts`, while it runs (each scan_hosts.py run now writes only its own pins, under a lock).
  A VM launched before keeps its Elastic IP until it ends. Every script refuses at its read a roster
  whose `instance` cell isn't an EC2 instance ID (`i-` and 8 or 17 hex digits), naming the row, or
  in which two rows name one instance. `grow_disk.py` refuses a VM that another row names too. A VM
  stopped at the run's read and started since (by the waker, say) is read again at its turn once
  that read is over a minute old. SSH also gets `UpdateHostKeys=no`, so that no ssh config makes it
  record a key of the VM's choice. `push_config.py --auto-result` (#996) says a row refused before
  any connection as the update counts it: `skipped`, `unread`, when its VM can't be told now (EC2's
  read failed, the VM stopped or with no address), `refused`, `roster`, when the roster names it
  wrongly; a run refused before any row exits 2 with no `auto result:` line.
- **A VM is found by its instance ID, the roster's new `instance` column** (#917):
  `power.py` and the admin bot's `power.StartStop`, `status.py`, `grow_disk.py`,
  `spare_idle_stop.py`, `push_waker.py`, the bot's plan targets and `!retire`'s check, the
  console's collector, and the available spares find a row's VM by its `instance`, and a spare's by
  its `instance_id` in `spares.json`, never then by an address: an address AWS assigns changes at
  each start, and AWS gives it to another VM once its own has stopped. A row without an `instance`,
  launched before, is found at its `ip`, its Elastic IP, as before; so nothing changes for a fleet
  until its rows have one. `power.py --wait` and the spares' idle stop try port 22 at the address
  EC2 shows for the VM in each round, never the roster's. Two rows that name one instance are a
  roster error, and a VM that two rows name, one by its instance, the other by its address, is
  never started or stopped for one of them alone. A spare that a row names, by its instance or its
  Elastic IP, is never offered, started, stopped or torn down as a spare: `teardown.py --roster`
  refuses it unless `--handed-over`, the deployer's own teardown of a VM handed over by hand
  (ORGANIZERS §7.2), and the bot's `!start spares` and `!stop spares` name the spares their plan
  lists. `push_waker.py` opts a row in only to a VM that is the row's alone, as `power.py` starts
  it: tagged as the row's (or a spare's, or as its `host` records), and named by no other row of
  the whole roster, `--only` or not; else it refuses, naming the row.
- **New VMs take no Elastic IP** (#917): `launch.py` (`!launch`) asks EC2 for an
  address it assigns (`AssociatePublicIpAddress`), which doesn't count against the Elastic IP
  quota, costs nothing while the VM is stopped, and changes at each start; the row records its VM's
  `instance`, and its address now in `ip`. A rerun reads an existing VM's address and allocates or
  associates no Elastic IP, a tagged one left free included; a VM launched before keeps its Elastic
  IP, and its row, named by that address, until `scan_hosts.py --rekey`. A row that names another
  instance than the VM tagged with its slug is left alone, and said. `adopt_spare.py`
  (`!adopt-spare`) takes a spare without an Elastic IP, reaches it at the address of its start,
  records its instance in the row, and refuses a spare a row names by its instance already (handed
  over by hand); it never probes a spare at an address EC2 no longer shows on it, refuses a spare
  that lost its Elastic IP to anyone but the row still holding that address with its fingerprints,
  and its next steps carry the lookup's flags. `teardown.py --roster` clears the `instance` and
  `ip` of a row whose instance it terminated, and `--spares-file` drops such a spare's entry, and
  drops a spare's entry with an `instance_id` only with its instance; `launch.py` no longer drops
  another spare's entry at a spare's address (#607), now that spares are found by their instance.
  `launch.py`'s `~/.ssh/config` snippet pins a VM's key under its instance (`HostKeyAlias`); it
  reads a new VM's address until EC2 shows it, two minutes at most, its dry run writes nothing to
  the roster, and its save leaves a row handed a spare, or cleared by a teardown, while it ran as
  that wrote it, failing that row; its `~/.ssh/config` blocks name only an address it read, never a
  stopped VM's old one, and none for a failed row; it drops a spares.json entry from before #154,
  without an instance, at the address of a spare it records; its `--admin-key` warning names a
  stopped VM without an address, never the one it had. A row named by an Elastic IP its VM no
  longer has fails, left as it is, never given AWS's address; a row named by its instance that kept
  another row's Elastic IP has its `ip` cleared by that row's run. `adopt_spare.py` clears, or
  refuses, a row launched before that holds the address of a spare's start too, and `teardown.py`
  forgets the instances whose termination EC2 took, even when its wait for them fails, and those an
  earlier run left recorded, clearing a row's `instance` and `ip` together or not at all. The bot
  offers a spare named by its instance at an address a row named by its own instance once had. A
  spare whose fingerprints a row holds, at whatever address, is never offered by the bot nor
  adopted, and `launch.py` keeps the entry of a spare that lost its Elastic IP at the address
  recorded while a row named by that address holds it, reported (`check …`): a hand-over by hand
  before #917. `launch.py` and `adopt_spare.py` never record an instance another row names by then,
  and `adopt_spare.py` never writes over a row changed while it ran; `adopt_spare.py` names a row's
  `instance` when it refuses a row that has a VM. `!set-workshop`'s DryRun launch check sends the
  request `launch.py` makes. A row whose `instance` names a VM that no VM tagged with its slug is
  gets no new VM over it, and keeps every cell: a live VM of the scope by that ID (a spare handed
  over by hand) is left alone and reported, an unknown or terminated one fails the row until its
  `instance` is cleared. `adopt_spare.py` refuses a spare whose Elastic IP moved to another VM
  during its start, before holding or retagging anything.
- **A teardown with `--roster` never ends a VM a row outside it names** (#917, "One VM, one row"):
  with `--roster` and `--only`, `teardown.py` refuses the whole run, nothing terminated, released or
  written, when a VM it selects is named by a row outside `--only`, by that row's `instance` or at
  an address EC2 shows on the VM, naming the VM and the rows; its dry run says the same, so the
  admin bot's `!teardown` and `!retire` plans are refused at plan time, and a `!retire` row's own
  teardown refuses it again at apply. A roster that doesn't read refuses the run; without `--only`
  no row is outside it. `--handed-over`, by hand only, lifts the check once the other row's work is
  synced. A protected participant's VM counts too, since `!retire` lifts its protection before its
  teardown. After an interactive confirmation, and before each try of a VM alone once EC2 refused a
  call, the roster and the VMs are read and checked again, a spare a row names included; a VM EC2
  already ended goes as any ended VM, its row cleared and its address released.
- **The trust fix's row of a stopped VM named by its instance reads `not reached: `** (#917):
  `trust_fix.py` gives a VM it can't tell now (stopped, or EC2's read failed) `not reached: ` and
  EC2's reason under `check`, such as `not reached: alice's VM i-… is stopped: it has an address
  only while it runs`, as a stopped VM at its Elastic IP reads `not reached: ssh: …`. A row the
  roster names wrongly reads its refusal, never `not reached`.
- **A halted rollout's later failure is named; the halt runs on into reads alone** (#1031
  items 8–10; ADMIN §2.4, ORGANIZERS §3.5). After `!rollout`'s `push_config.py` exits 3 (it
  halted its starts, with every row done), its status read, if it fails, is now named in the
  result's title first, `… admin/status.py exited 1.
  Nothing after it ran; step 1 had halted its starts: tell a deployer`, where the title named
  only the halt and said the steps after it ran, while the release went unrecorded. The halt's
  own title, and the release recorded as for a `✅`, now go with the same test (`halted_done`):
  every step ran and exited 0 but the halted one. The apply runs on past such a halt only into
  steps that read (`READS_AFTER_HALT`, the rollout's status read; `!trust-fix` has no step
  after its fix), so a later verb that chains a change after one stops there, as at any
  failure. Under the trust fix's table, a VM whose stop after
  its fix failed no longer reads `stopped after its fix`: its line says that the stop failed,
  and may have reached EC2 all the same (an answer lost), and still gives `!start <slug>` first,
  harmless on a VM that runs.
- **`!status` and a rollout's plan compare the five rollout settings each VM reports with the bot's
  record** (#1163; ADMIN §2.4, §3). `!status` says, above its line from the
  record, which of the rows read run with another `steer`, `multi-party`, `raw-log`, `unmentioned`
  or `claude-effort` than the record has; what a VM's config has that its bridge doesn't run with
  yet; each `!unmentioned` a participant chose that the read gives, the default's own value too,
  which neither a rollout nor a restart rewrites (zab before 0.2.19 doesn't use it);
  and which rows or settings couldn't be compared, and why: a VM stopped or unreachable, a bridge
  that isn't active or whose state didn't read, a zab before 0.2.27, which reports none, a value
  that doesn't read. A VM stopped, unreachable or with no state of its bridge has no choice named.
  Those are never taken to match. A `!rollout`'s plan says, under its first line on the settings,
  what the rollout overwrites on a VM beyond the changes from the record, with a command that keeps
  a VM's own value. What a VM reports is shown only as one of a setting's known values, or as
  unreadable. It is shown, not hashed; it changes neither the record nor what a rollout writes.
- `provision_repos.py` reads every page of a repository's deploy keys, where it read the first
  100 alone, so that a repeat `!provision repos` of a repository with more than 100 found the
  VM's key unread and posted it again, which GitHub refused (`HTTP 422 Validation Failed`) (#1352).
  Its invitations are read whole too, as `roster_import.py`'s check of a login is, and its private
  repositories were already. A refusal from GitHub now says GitHub's own words after its message,
  such as `key is already in use`, each on one line, redacted and cut, at most three of them.
- **A fleet wheel that is damaged, or that no record names, is refused before anything reads it**
  (#1364, #1462, #1258, #1273, #1286, #1299, #1335). `!rollout`'s plan, `!adopt-spare`, `!status`
  and `push_config.py` compare a wheel of the server's with the SHA-256 that `deploy.sh` recorded as
  it placed it, before they open it. In 0.2.26 none of them did: a wheel with a damaged
  `zab/pins.py`, say, was taken for a release without pins, which leaves the agent CLIs as they are.
  - Other bytes are `… is damaged (its SHA-256 isn't the one deploy.sh recorded as it placed it)`.
    A wheel that no line of the record names, copied by hand, or left by a run of a release before
    0.2.27 cut before its record, is `… can't be checked: /opt/zab-admin/deploys.jsonl, deploy.sh's
    record of the wheels it placed, doesn't name it: …`. The upgrade notes say how to find one
    before a rollout does.
  - Each refusal of a server's wheel that must be placed again ends with the one command that does
    it, for a deployer's own machine (BOOTSTRAP §11): it moves the wheel aside, then runs that
    release's `deploy.sh --wheel`, which records it.
  - `zab/config.py` and `zab/pins.py` are read from a wheel only as stored or deflated members of 1
    MiB at most, by the size the wheel lists, and as Python compiles them, from their bytes. What
    Python refuses is the release's own fault, not the copy's: `the release's zab/config.py: doesn't
    parse: …: give the fleet a release whose zab/config.py parses`, and the same for `zab/pins.py`.
    A wheel that lists no `zab/config.py` is `cannot read zab/config.py of the wheel …`. A hand
    run's `dist/` wheel has no record, and is read with these checks alone.
- A plan's note holds 900 characters, not 600, so that such a command is never cut (#1462).
- **Idle stop never reads a VM in use as idle for a time edited into zab's store** (#1371;
  `workshop/admin/idle_stop.py`). Its timer read the store's newest activity with `float`, and
  SQLite's `max` puts text above every number, so a time edited by hand to `'nan'`, `'-inf'` or
  any text that `float` reads as a past time hid a message taken a minute ago, and the VM could
  power off in use. It now reads that time as `zab status` does (#1354): one that isn't a finite
  number is unknown, which holds the VM, and its log names it: `cannot read zab's newest
  activity (not a finite time)`, or, for a blob, which the timer's read as `agent` can't pass on,
  `cannot read zab's database (…)`. A running turn's start that isn't a time gives it no age;
  and the time the background jobs became unknown, its own record, is read as unreadable when it
  isn't a finite number (from now), not lifted at once. It takes effect on a VM with the next
  rollout that installs idle stop.
- **Idle stop and the sentinel read a rollout's hold alike, and no damaged value holds a VM up
  unexplained** (#1387; `workshop/admin/idle_stop.py`, `zab.tools.sentinel`). A hold
  (`/run/zab-idle-stop.hold`) that isn't text or isn't a finite number now counts for an hour from
  its file's mtime for both, and no hold counts for more than a day from it. Before, `nan` counted
  as no hold, `inf` or a time far ahead held for good, and one that isn't text failed the sentinel's
  `!restart` and `!vm`. A running turn whose recorded process group can't be one (2^31 and more, for
  one) ended idle stop's every tick with a traceback, so that the VM never stopped and no log said
  why; it now holds the VM and, when no other turn runs, is named: "a claude turn whose process
  group can't be checked". A newest activity in the future still holds the VM until the timeout
  after it, and the verdict now says so, "zab's newest activity is dated 42 min in the future", not
  "zab active 0 min ago"; so does the check of a rollout's `if-idle`, and of a VM it started.
  `--dry-run` no longer restarts the grace after a login. The bridge's recovery after a restart read
  the same process group and failed on such a value: it now signals nothing for it, and settles the
  turn as interrupted. The sentinel's part comes with a rollout, and idle stop's with the next
  rollout that installs idle stop.
- **A `!retire` checks the roster's claims before it lifts a VM's protection** (#1404, item 1;
  ADMIN §3, ORGANIZERS §5.3): `protect.py --off --roster`, the step before each row's teardown
  in `!retire` and the month end, and `!protect off`, refuses the whole run, nothing changed, dry
  run or not, when a VM it selects is named by a row outside `--only`, by that row's `instance`
  or at an address EC2 shows on the VM, which `teardown.py --roster` refuses to end (#917).
  Before, a row changed after the plan, or weeks after a month-end schedule, left that VM running
  unprotected, and the row's line said its VM "may be gone". Now the row stops at `protect`, its
  cell `failed: another row names its VM`, its termination protection unchanged; the refusal says
  which row is likely wrong, by the VM's `participant` tag (a stale `ip`, as a rule). A conflict
  that appears after the protection off, by a hand edit within the apply, or by any change while
  a month-end run interrupted by a restart waits to be resumed (its protection off, on record, is
  not run again), is still refused by the teardown after the
  protection off ran: `teardown.py` exits 3 when it was refused, with VMs it read and none of
  them seen ended, before it sent any termination, such a row stops at `teardown` with
  `failed: nothing terminated`, and its line says that its VM is still there and, when the
  `!retire`'s protection off ran, that it may no longer be protected (#1484, below).
  `protect.py` now writes termination protection on whatever EC2 reads (`set termination
  protection on again`), since a read can lag behind a `--off` of moments ago.
- **`teardown.py` checks each VM just before its own try, and reads less to do it** (#1404,
  items 2 to 5 and 7; its module doc, "Read again"). After an interactive confirmation, and for
  each round of tries alone once EC2 refused the call for all, the VMs are read again in one call
  per 100 of those IDs, live and ended together, their tags checked locally, rather than every
  `--only` slug's lookups again; and just before each try alone, the protection of a live one
  read unprotected first is read again, and with `--roster` the roster too, a local file, parsed
  again only when its bytes changed. So a row written during one VM's call is seen before the
  next VM's, and so is a protection set then, once EC2 reports it: EC2 may still report a
  protection set moments ago as off (#378), and that VM is then submitted. A VM read unprotected
  first that a read again finds protected is not submitted after that read (`protected since the
  first read: kept`), its address kept.
  `--handed-over`, and a run without `--roster`, still refuse a VM no longer selected (retagged,
  or gone): `--handed-over` lifts the roster's checks alone. Exit 3 now also needs a VM read,
  none of them seen ended (a `--strict` run whose kept VM was ended by hand meanwhile exits 1),
  nor its protection read again failed, and `--help` gives the exit codes. After the question,
  with `--only`, a roster that doesn't read refuses a run that found no VM too, its free
  addresses kept (exit 1).
  The `keep` line's hint gives `protect.py --off --roster … --only <slug>`. The refusal of a VM
  one row outside the run alone names speaks of a spare handed over by hand only when the VM is a
  spare's. A `!retire` row stopped after a failed start that `unsynced` tolerated no longer says
  that its VM runs: `its VM may be stopped (its start didn't succeed), with …`.
- **`!launch` no longer points a row back at a VM that was replaced by hand** (#1405). A row with no
  `instance`, launched before #917, names its VM by its Elastic IP. If the VM tagged as the row's
  has another one, `launch.py` wrote that address into the row; a broken VM replaced by hand keeps
  the row's tag, so the row could go back to it. Such a row now fails, and its line says what to
  check before the next `!launch` of it. As before, an `ip` that another row's VM has now is
  cleared. Also:
  - a row whose `instance` is another participant's live VM fails the launch; one whose `instance`
    is gone fails with every cell to clear in one line (`host`, `ip` and `instance`);
  - an Elastic IP tagged as a row's or a spare's that is on no VM is listed with the command that
    releases it: it costs money;
  - `!adopt-spare` no longer refuses a spare that it started because EC2's instance list was late
    to show the spare's Elastic IP, which its address list had shown on it.
- **Two scripts that write a roster at once keep each other's changes** (#1406). Each re-read the
  file just before its write, but two run by hand at the same moment could read before either wrote,
  and the later write dropped the other's cells. Every script now holds the roster's lock from that
  read, or from its check that the file is the one it read, to the write. Of two that set the same
  cell, the later one's value stays, as before.
- **The spares' record, `spares.json`, keeps every spare** (#1406). A spare that was stopped at a
  rerun of `!launch` with `spares=N` has no address and was left out: missing from the record, it
  was never written back, and the host keys read from its console were lost. It is now recorded by
  its instance, and the bot offers it. A record that doesn't read refuses the launch, where it was
  replaced by that launch's spares alone. And `!adopt-spare` puts its mark into the record as it is
  at the end of the run, no longer into the copy it read minutes before.
- **`!start` and `!stop` of a spare refuse one whose host keys a roster row holds** (#1406), as
  `!adopt-spare` does: it was handed over by hand and never marked. So does the step that gives a
  spare its idle stop. And a row that kept the address of a VM torn down, which AWS then gave a
  spare, no longer starts or stops that spare, when the host keys of both are recorded: the refusal
  says to clear the row's `ip`.
- **Two rows at one `ip` refuse the roster in every script that reads it before it acts** (#1406),
  unless each has an `instance`, as `workshop/admin/README.md` §4 said. The scripts of
  `workshop/aws/` took such a roster: `!grow-disk` grew one row's VM and never said that the other
  row was stale, and `!start` and `!stop` left the two rows out and served the rest. They now
  refuse it before anything is done, with the fix: `!launch` of the row whose VM has the address,
  which clears the other row's; if both rows keep it, as when neither's VM has it now, a deployer
  corrects the roster.
  A run that had begun still writes its work, and another workshop's `!roster sync` or import is not
  stopped. `teardown.py` refuses it where it reads the roster before it ends a VM, which
  `workshop/aws/README.md` says; elsewhere it ends the VMs and clears both rows, as before.
- **`!adopt-spare` keeps on the waker of a row opted in alone** (#1407). With the waker on for the
  row and not for the whole workshop, the row's waker entry named the VM that the spare replaced
  until somebody sent `!waker on alice`. The hand-over now opts the new VM in, before its idle
  stop, as it does where the whole workshop's waker is on; its plan shows the step.
- **`!status` ends with a line for each waker entry that is no longer its row's** (#1407), five at
  most: `⚠ alice's waker names another VM than the roster's: send !waker on alice.` It is the line
  that the bot posts in `#<ws>-fleet-alerts`. No line while a plan of the workshop is approved or
  applying.
- **A `!rollout`'s plan no longer fails on a waker config damaged by hand,** nested too deep to
  parse, or with a number of thousands of digits for a bot's name (#1407): the first is one that
  can't be read, which the plan says, and the second names no row.
- **Refusals for a VM's tag name `!roster retag`** (#1522): `!waker on`'s, and `!retire`'s where the
  VM isn't tagged as the row's. The plan of a `!roster retag` is refused where a volume or an
  address on the VM is tagged `zab-admin`, which the server's role refuses to tag.
- `trust_fix.py --start-stopped`, and so `!trust-fix`'s apply, says `not reached: ` and why of a VM
  whose EC2 read failed, as its plan does; the row gave EC2's error alone when the read that starts
  VMs had worked. A row with no VM is skipped there too, where, in a roster that names a VM by its
  `instance`, it counted as not done. `workshop/admin/README.md` §10 gives the hand run without a
  server with the region and scope tags such a roster needs (#1409).
- **What `--start-stopped` says of a VM it started** (#1410), in `!rollout` and `!trust-fix`. A VM
  that EC2 no longer lists after its start read `left running`, with a `!stop` that would find no
  VM; it now reads that it is no live VM of the workshop's scope. The line of a halt says that the
  use `or the start` of 3 started VMs in a row couldn't be read. And one whose start could be read
  ends a run of those that couldn't, so the halt no longer comes a VM early.
- **`status.py` and `!status` say that a VM stopped during the read though another region can't be
  read** (#1410). A VM that SSH can't reach is looked up in EC2 a second time, since it may have
  stopped meanwhile. One region's failed read skipped that for every row, and since the read takes
  every row's region, `!status alice` too read `unreachable` for a VM that had stopped. The regions
  that could be read are now read again. The failure is said, as `EC2 lookup failed (…)` and in
  `--json`'s `ec2_error`, only while a VM is still unreachable.
- A rollout or a trust fix that halts its starts now says `as the use or the start of 3 VMs in a
  row that it started couldn't be read`: since 0.2.27 a start that can't be read counts too.
- **A VM stopped or started during a rollout or a trust fix is seen as it is now** (#1410;
  workshop/admin/README.md, "Either way" and §2.4). For VMs named by their `instance`:
  - A row whose `region` is another than the run's is refused before `--start-stopped` starts
    its VM: `alice's VM i-… is in us-east-2, not us-west-2`. Its VM was started, then stopped.
  - A VM that was running when the run read EC2, and has been stopped and started since, is
    reached at its new address: EC2 is read again once the read is a minute old, and when the
    first connection to a VM fails before the login. The host key is still the one pinned under
    the instance, and every check of the row is made again. A later read that fails no longer
    refuses every row left.
  - A VM that the waker or a `!start` started in the run's first minute is worked on, where its
    row said `not reached: … is stopped`; it is left running, as before.
  - A VM that AWS gives, at its start, the address another row still keeps is refused at once,
    `started, but alice's VM i-… is also carol's in the roster: fix the roster: stopped again`,
    where its row waited 5 minutes and said `lets no login in`.
  - A VM the run started, that someone else stopped and started again before the run's own
    stop, is left running: `started, left running: someone else started it again since; if
    nobody uses it: !stop alice`. The run compares EC2's `LaunchTime` just before each stop, and
    where it can't be read it leaves the VM running too, and says so; such a VM was stopped.
- `scan_hosts.py`, with `--rekey` or without, says `known_hosts NOT written` and why, and exits 1,
  when it can't write its first pins or take the file's lock, where it ended in a traceback. No key
  is recorded then, and the roster is as it was (#1411).
- `scan_hosts.py --rekey`, new in this release (#917), takes the rows it named from the roster's
  save itself, not from a second read of the roster. If the pins of rows it could not name can't be
  taken back from `known_hosts`, it names each with the command that removes it and exits 1. It
  refuses a row recorded in another region than `--region`, naming both (#1411).
- **A rollout's `agent_clis.py` judges a VM's Codex by its program's SHA-256, and no longer runs it
  to ask** (#1413; `workshop/admin/README.md` §2), as it judges Claude Code. Before, another program
  that printed the pin's version stayed, and the rollout said nothing. Now it is replaced, and the
  row says `codex 0.177.3 (not the pin's file) → 0.177.3`; where the VM's Codex daemon still runs
  from the changed package, the row fails with nothing changed, and says to stop the daemon first.
  The hash is `CODEX_BIN_SHA256` in `src/zab/pins.py`. A rollback to a release before v0.2.27, which
  has none, asks Codex its version, as before. The doctor that the rollout runs afterwards still
  runs `codex --version`, also where Codex couldn't be replaced. Where either CLI is replaced at the
  pin's own version, no older version is removed: the previous one stays for a rollback.
- **A rollout's `agent_clis.py` no longer runs the VM's Claude Code to see whether it is at the
  pin** (#1413; `workshop/admin/README.md` §2): Claude Code is current when `~agent/.local/bin/
  claude` resolves to `versions/<pin>`, an executable file with the pin's SHA-256, as
  `build.sh`'s check has it. Its `--version` ran whatever the link named, unchecked. The pin's
  path holding other bytes is replaced, and the row says `claude 2.1.311 (not the pin's file) →
  2.1.311`. A `~/.local/share/claude/versions` reached through a link fails the row, nothing
  changed.
- **`!roster remove` and `!roster restore` take several slugs in one plan** (#1428; ORGANIZERS
  §3.1, ADMIN §3.1a): `!roster remove alice bob carol`, one plan, one approver, no phrase, as for
  one row. The rows are named as `!retire` names them, each once, never `all`, `spares` or a
  spare, and the usage lines are `!roster remove slug...` and `!roster restore slug...`. The
  dry run, and the result, have one line per row, each a one-row removal's. All or none:
  `roster_sync.py` checks every row before it changes any, at the dry run and again at apply,
  and when a row is refused (named twice, not in the roster, its mark already as asked, or, for
  `--remove`, anything provisioned for it) prints a `refused:` line for each such row and writes
  nothing, so that the plan's refusal shows them all. Otherwise it writes the roster once, with
  its `.bak`. `roster_sync.py --remove SLUG…` and
  `--restore SLUG…` take one slug or more, one argument each (a flag given again adds to the
  first's). One slug prints what it always did, so the setup runbook's step 5 stays right.
  `!help retire` no longer explains SEL, which its usage doesn't have: it never takes `all`.
- **One slow answer of the server's metadata service no longer fails a rollout's row** (part of
  #1430). The scripts take their AWS credentials from the admin server's role, through that service,
  which botocore asks once, for a second; a script that got none failed with
  `Unable to locate credentials`, and the command had to be sent again. The scripts, `!waker on`'s
  among them, now look up to four times over about 7 seconds. Run by hand on a machine without AWS
  credentials, a script says so up to 13 seconds later than before.
- **`zab service install` and `uninstall` take as zab's only a unit that zab wrote** (#1435, #1528):
  a regular file with one link that begins with zab's marker, read without following a link. No byte
  of a file that isn't UTF-8 reaches a rollout's row. Such a file under a `codex-app-server*` name
  that the install doesn't write no longer fails it: without the marker it is left alone; with it,
  the install stops and removes it. Under a name the install writes, a file without the marker still
  fails it, and changes none (`refusing to overwrite unmanaged unit: …`). `uninstall` names a linked
  unit and fails, before it stops anything. `zab service install` takes a unit as stopped only where
  systemd says `inactive` or `failed`.
- A rollout removes a VM's sentinel only after a `zab service install` that succeeded and wrote
  none, no longer before every install, so a failed one doesn't cost the VM its sentinel (#1435).
  The row of a failed service step shows the install's own error, not systemd's `Removed "…"` line.
- The note of a row whose `config.toml` didn't go in after its release now reads `the new release is
  installed, but not its config.toml: a bridge already running there runs on, and its next start
  would run the new release on the old config; roll this row out again` (#1435), true of a fresh VM
  too, where no bridge runs.
- `push_config.py --if-idle --auto-result` prints last one bounded, redacted JSON line per row: its
  outcome (`updated`, `skipped`, `refused` or `failed`), kind and reason, and what the row was left
  with (#996). It is for an automatic update of idle VMs by the admin server, which isn't built:
  nothing passes the flag.
- **A script's ssh session stays open while its command is silent** (part of #1445;
  `workshop/admin/README.md` §0). ssh now asks the VM for an answer after each 30 s of silence, as
  the image build's sessions do, and ends the session when the VM has given none for 5 minutes. A
  command may be silent for many minutes, long enough for a NAT or a firewall to drop its
  connection, and since the scripts read no ssh config file, a deployer's own `ServerAliveInterval`
  no longer applied. A VM that is gone in the middle of a command now fails its row after about 5
  minutes.
- **The scripts' ssh and scp to a VM read no ssh config file** (part of #1445;
  `workshop/admin/README.md` §0). `admin_common.ssh_options`, which every session to a VM takes
  its options from, the bot's and a deployer's by hand, now starts with `-F /dev/null`, as
  `join_server.py`'s own sessions did. Before, `~/.ssh/config` and `/etc/ssh/ssh_config` applied
  to what the options left open: they could send a session through a proxy or to another host,
  add a key to those offered, or name another source of trusted host keys. **Upgrading:** nothing
  changes on an admin server set up by BOOTSTRAP, nor for a deployer who follows BOOTSTRAP §2.1
  (the key in `ssh-agent`, named by `ZAB_SSH_IDENTITY`). If you run the scripts by hand and your
  own config file supplied something for the VMs' addresses, supply it otherwise: a key
  (`IdentityFile`) by `ZAB_SSH_IDENTITY`, an agent (`IdentityAgent`) by `SSH_AUTH_SOCK`, and a key
  macOS's keychain held by `ssh-add`. A proxy (`ProxyJump`, `ProxyCommand`) has no replacement:
  run the scripts from a machine that reaches the VMs' port 22. `deploy.sh` still reads your
  config file, whose entry for the server BOOTSTRAP §3.6 has you write.
- **`!new-workshop`'s plan is refused when another user has the new bot's address already**
  (#1449; ADMIN §2.9). It looked for a taken name in Zulip's bulk user list, which can leave a
  user out (#1093), and never looked at the address: Zulip then refused the bot at the apply,
  after the participants' channel was made. The plan and the apply now read that one address
  (`GET /users/<name>-admin-bot@<organization>`), and say `MISSING: a user has the new bot's
  address, …, already (a renamed or deactivated bot keeps its address): choose another workshop
  name`, with nothing made. A read that fails, but for no such user, makes nothing either.
- **`!roster sync` counts the name of a bot in the participants' channel that the bulk list leaves
  out** (#1449; ADMIN §3.1a), as when the list has it: the slug it is named after is taken, and
  that slug's row, once its person has left the channel, is left alone, not removed.
- **A rebind by hand no longer clears a recorded Zulip ID because the bulk list leaves its user
  out** (#1449; ADMIN §2.5). `zulip_provision.py` without `--no-rebind` now reads that user from
  `GET /users/<id>`, as it does with the flag, and decides the row as if the list had them: the
  ID stays when that user is an active human and the only match for the roster's e-mail among the
  addresses `zab-provisioner` sees. When another row has that user's e-mail now, a run of the
  whole roster moves the ID to that row, and a run with `--only` that row refuses it. A read that
  fails stops the run with nothing changed.
- **A rebind by hand that clears a row's recorded Zulip ID says so** (#1449; ADMIN §2.5).
  `zulip_provision.py` without `--no-rebind` clears the ID of a row whose roster e-mail binds
  nobody, and its output said only `not on Zulip: invite …`. The row's notes now add `warning:
  zulip_user_id <id> cleared: no active user this key sees has the roster e-mail (they may hide
  it)`, in the dry run too. A row whose ID it clears for another reason, such as two rows that
  match one user, names the ID beside that reason. The bots always pass the flag, and clear none.
- **`!provision zulip` says which rows may still admit their roster e-mail** (#1459).
  - **After an apply,** a line under its table names the rows it bound that have a VM:
    `newly bound, with a VM: alice, bob`. Until each row's next rollout and next `!waker on`,
    its bots and waker may still admit whoever holds its roster e-mail. ORGANIZERS §3.3 gives
    the sequence, the waker first, that writes the Zulip ID.
  - **A row refused with `… now matches user <other id>`** gets a line naming the row, the
    recorded ID and the other user's, who may still drive its agents and wake its VM until the
    row's next rollout and next `!waker on`. Ask the participant first whether the account is
    theirs: if so, a deployer rebinds the row by hand (ADMIN §2.5); if not, or if they can't
    be asked, the sequence closes the row at once.
- **A participant is admitted by their Zulip ID alone from the first push after their roster row
  records it** (#1459). Until that push, the row's e-mail still admits whoever holds that
  address, as before: the items below say which push, and when the upgrade's own restart does
  it for the waker. From then on the address admits nobody: not another member who comes to
  hold it, and not the participant's own second account, which waits for a rebind by hand.
  Before, `push_config.py` and `push_waker.py` wrote the e-mail beside the ID, and the bots and
  the waker admitted both, so a member who came to hold a row's address could drive the
  participant's agents and wake their VM.
  - **The bots** take the ID alone at each row's next `!rollout` from a server on this release.
    Until then a VM keeps the config it has.
  - **The waker** takes it at once, from the restart of `!upgrade-server`: it reads no e-mail in
    an entry that has a Zulip ID, whichever release wrote the entry (SPEC §13.4). A row bound
    after its last `!waker on` keeps its e-mail there until a `!waker on` that names it.
  - **A participant whose Zulip account was replaced by a new one** is no longer admitted by an
    address the new account holds. The organizer confirms with them that both accounts are
    theirs, and a deployer rebinds the row by hand (ADMIN §2.5, *A rebind by hand*); its
    `!waker on` and `!rollout` then admit the new account alone.
  - `!waker on`'s dry run reads `allowlist 1 Zulip user ID(s), 0 e-mail(s)` for a bound row.
- **`!upgrade-files` reads the deploy record as the upgrade's plan does** (#1462 item 6). Its
  read of the running release's last bootstrap or upgrade record, `upgrade_files.deployed`,
  now takes the rule of `deploy.sh`'s and `upgradehelper`'s readers: lines as a text file
  splits them, a line holding a `[` or other than one `{` skipped before any parse, and one too
  deeply nested skipped rather than raising. Every difference is on a line `deploy.sh` never
  writes. The two readers of `wheel` records say, at their code, why they need no such rule.
- **A `!retire` row's line says what its steps did to its VM, under `unsynced` too** (#1463,
  item 5, from Codex on #1453). A row with no VM at apply, whose VM steps are `skipped: no VM`,
  is said to have none: `no VM was found; the waker is off` where its waker step ran, rather than
  `its VM may be stopped (its start didn't succeed)`. A row left by an apply that stopped after
  its protection off reads its `start` and `final-sync` cells: `its VM may be stopped (its start
  didn't succeed)` and `its final sync didn't succeed` where `unsynced` tolerated their failure,
  rather than always `its VM runs, synced`.
- **`teardown.py` reads each address again just before it releases it, and keeps a failed
  chunk's read to its own VMs** (#1463, items 1 and 2, from Codex on #1453). After every
  termination and its wait, each Elastic IP is read again just before its own release: one that
  EC2 now shows on anything but a VM the run ended (associated by hand since the first read, with
  a VM outside the run too), or no longer selected (retagged, or gone), is kept, `keep …:
  associated with … since the first read: not released`, and so is one whose read fails; the run
  then fails (exit 1, or 3 for a `--strict` run that kept its VMs and sent no termination).
  Before, an address free at the first read was released whatever held it by then, and in a
  default VPC that disassociated it. In a round of tries alone, a read again of more than
  `IDS_PER_READ` (100) VMs whose one chunk fails refuses that chunk's VMs alone: a VM another
  chunk found ended goes as any ended VM, its row cleared and its address released, where it was
  refused before, to be cleared by the next run.
- Three scripts no longer print a bare `ssh ubuntu@…` to paste, which goes by your own SSH
  configuration and lists of host keys (#1484). `launch.py`'s warning about `--admin-key` names
  ORGANIZERS §7.1's login by hand, which pins the VM's key, and §7.2's for a spare. `export.sh`
  names `collect_exports.py`, which also checks the archive. When `adopt_spare.py` can't start a
  spare's idle stop again, its command reads no configuration and no list of host keys, so that
  ssh asks about the key each time, and the line says where to find the answer.
- **The line of a row that an earlier month-end run held no longer guesses at its VM** (#1484;
  ORGANIZERS §5, ADMIN §11.5). In a run that went on after a restart, a row stopped at its start
  could read `its VM is as it was` though its idle stop and its waker were off already; one that
  the run never came to, `its VM runs`, which nobody had looked at, or `not reached`. Such a row
  now reads `an earlier run may have done some of its steps, so its idle stop and its waker may be
  off, and its bridge uninstalled`, then
  that `!status alice` shows whether its VM runs, and has the whole way back into service, as a
  cancelled row does.
- **Where the fleet's waker isn't on, a stopped row's way back says when to leave idle stop off**
  (#1484; ORGANIZERS §5.3). The line gave `!waker on bob` (if it was opted in), then a rollout with
  `idle-stop=60`: for a row never opted in, a VM that stops and that no message wakes.
  The line now gives that rollout without `idle-stop=60` too, for a row that wasn't opted in. With
  the fleet's waker on, the line is as it was, but for a row whose VM only lost its idle stop, the
  waker's own step having failed: its `!idle-stop 60 bob` now says `(if it was opted in)`, since
  `!waker off bob` may have opted it out by name.

  **Upgrade note:** a script or a runbook that matches these lines reads the new words.
- **The lines after a `!retire` that stopped say only what its cells establish** (#1484, items
  9 to 14). Where a row's protection off ran, or may have, and its teardown isn't on record as
  `ok`, the result and the restart report end its line with one sentence: `Its protection off ran:
  its VM, if it is still there, may no longer be protected (ORGANIZERS §5.3).`, or its `may
  have run` form when the step failed after it may have lifted the protection, or a restart may
  have cut it (never after a timeout, which stops the whole apply). A month-end run's row
  cancelled or stopped by its guard before its teardown gets it too. A row with no VM, one
  whose protection off didn't run, and one whose teardown is on record as `ok` get none. The line
  offers no `!protect on` (a teardown that failed after its protection off offered it before):
  whether it reaches the VM lifted depends on what changed since, so ORGANIZERS §5.3 says
  once how to protect the VM again, checking that `!protect on`'s plan names each instance the
  protection off's own output named, and when a deployer does it. A row whose start ran and no
  step after it says `its VM was
  running after its start`, where it said `its VM is as it was`. A row left part way after its
  export ran is sent again without `export`, as a stopped row already was, so its archive isn't
  made twice. A row with no VM at apply is offered no way back into service (`!waker on bob`
  before), and the restart report lists its `skipped: no VM` steps as skipped, never done, and
  says `No VM was found` where it said `Its VM is as those steps left it`, or, retired,
  `retired, no VM found (… skipped)` where it said `every step done`.
- **A `!retire` stops a row whose tag moved to another VM since its approval, and names the VM
  approved where its protection off ran** (#1484, items 24 to 27; ADMIN §3.3, ORGANIZERS §5.3).
  Just before a row's protection off, and just before its teardown, the bot reads which VM
  carries the row's tag, as a month-end run already did. On another VM, a second one or none, or
  when EC2 can't be read, the row stops there, its cell `stopped: its VM changed (i-… → i-…)` or
  `stopped: its VMs can't be read`, where the script acted on whatever had the tag by then, and
  a teardown that found nothing counted as done. The sentence on a row's protection off, in the
  result and in the restart report, now ends with ``The VM it was approved for: `i-…`.``, and
  the step's audit record holds it as `vm`. ORGANIZERS §5.3 says to approve `!protect on bob`'s
  plan when its dry run names that VM, even beside a second one that carries the tag.
- **A month-end row cancelled during its run gets the commands that put it back in service**
  (#1238): `To put it back in service instead: …`, the waker and a rollout with the row's own
  release and the fleet's idle-stop minutes, whichever steps before its teardown ran, where the
  line spoke of `the commands below the steps it ran` and gave none. It says that the rollout
  restarts the bridge, which interrupts a turn running on the VM.
- **A `!retire … export` never names an archive that isn't there** (#1484, item 17). For a row not
  provisioned `collect_exports.py` has nothing to export and exits 0, and the row's `export` cell
  read `ok`. When no new archive was stored it now reads `failed: no archive`, which stops the row,
  or under `unsynced` is said in the headline (`torn down unsynced: bob (export failed)`).
- Under `unsynced`, a row whose idle stop off failed is no longer said to run: `its VM ran after its
  start, and may have stopped since (its idle stop off didn't succeed)` (#1484, item 18).
- A row stopped at its own start reads `its VM may have been started with the other
  rows', and is otherwise as it was`, where it read `its VM is as it was`: the plan first starts
  every row's VM at once (#1484).

  **Upgrade note:** a script or a runbook that matches `the commands below the steps it ran`, or a
  row's line that ends `(ORGANIZERS §5.3).`, reads the new words.
- **`scan_hosts.py --rekey` and `!waker on` take a spare's VM for a row only by the row's
  `instance`** (#1484, items 6 and 7). A row without one, whose `ip` is stale (its VM gone, its
  Elastic IP released by hand), may find at that address a spare that AWS gave it since, and the
  waker's opt-in took it, so the waker could start the spare for that row. Both now refuse such a
  VM, nothing changed: `the VM i-… at its ip is
  tagged participant=zab-spare-N, a spare …`. A spare handed over by hand before #917, named by
  its Elastic IP, is refused the same way, since neither can tell it from a stale address: name
  it as ORGANIZERS §7.2 names one now (its `instance` and `host_keys` from `out/spares.json`),
  run `scan_hosts.py` without `--rekey`, then `!waker on` it. `teardown.py` reads each address
  just before its release by its allocation ID, one record however many Elastic IPs the
  workshop has; and a run refused at its first check, the roster not reading, whose only VMs
  read are protected spares, exits 3 (no termination sent, each VM still there), where it
  exited 1.
- **A refused `!adopt-spare` says what it leaves** (#1488). After a refusal, a stopped spare that
  the adoption had started is left running, and one that was handed over by hand may have no idle
  stop to stop it: the refusal now ends with the `!stop` for it, unless the VM is going down
  already. A refusal because the spare's key couldn't be pinned said `nothing changed`, even after
  that start; it now says `nothing held, retagged or written`, as the others do.
- **`!adopt-spare` asks the VM itself before it retags it** (#1488). A deployer who gives a row a
  spare by hand (ORGANIZERS §7.2, "A broken VM") changes their own copy of the roster, so the
  server still offered that VM, and an adoption retagged it as the late joiner's before
  `push_config.py` refused it. `adopt_spare.py` now reads the VM's own record and hostname, over
  the SSH connection it already pins, before it holds the spare's idle stop or retags anything,
  and refuses unless they are that spare's. A stopped spare is started first, since only a
  running VM can be asked, and is left running after a refusal. A spare without `host_keys` in
  `spares.json` is now refused at the dry run: its record can't be read over a pinned connection.
  ORGANIZERS §3.7 says how to record its fingerprints, or to replace it.
  A hand-over by hand cut before its step 4 still reads as the spare, so the rule stays: never
  name such a spare in `!adopt-spare`.
- **`check_keys.py` says which rows still hold a bot key that no longer works** (#1489). After every
  bot was given a new key, each workshop needs a `!provision zulip`, a `!waker on` and a
  `!rollout`, and nothing said that one was forgotten. A deployer now runs this read on the admin
  server (BOOTSTRAP §17 step 7): one request to Zulip, then a table of the rows whose copy in
  `out/`, at the waker or on the VM isn't the current key, with the plans that write it again. It
  changes nothing and prints no key.
- **`!provision zulip all` is no longer refused whole for one row it refuses** (#1489), such as one
  whose binding changed. The plan names the rows it skips first, `refused, and skipped by the apply
  too (1): carol`, each with its reason in the table, and approving it provisions the others; the
  result ends `❌` while a row is skipped. The apply never provisions a row that its plan showed as
  refused, whatever changed in Zulip meanwhile: send the plan again for it. A plan in which every
  row is refused, or a row has a note of another kind, is refused whole as before.
- **A bot's key file is replaced whole** (#1489). `!provision zulip` emptied a row's
  `codex.zuliprc` in `out/` and then wrote it, so a full disk, or a run killed at that moment, left
  the row a damaged key. The new file is now written beside the old one and renamed over it.
  `push_waker.py` does the same with the copies it installs on a waker's own host.
- **`!start`, `!stop`, `!grow-disk` and `!teardown` count a row without a name too** when they look
  for two rows at one `ip` (#1406), as the admin scripts do. Such a row, its name deleted by hand,
  was passed over.
- **`!status` gives no `!waker on alice` that is refused** (#1407). A row whose VM a `!teardown`
  ended keeps its waker entry until a `!waker off`; the entry is compared with the row again once
  the row has a VM.
- **`!adopt-spare`'s plan says when the waker's config can't be read** (#1407), where it said that
  the row's waker isn't on.
- **After a compromise, every bot the provisioner owns gets a new key, the admin bots aside**
  (#1489; BOOTSTRAP §13.3 step 6, §17 step 7; ADMIN §1.7). `GET /bots` gave the provisioner's
  old key the current key of every bot it owns, not only of the rows a backup holds. The new
  `workshop/admin/regenerate_bots.py` regenerates the key of every bot that `GET /bots` lists for
  the new key, once per server. It leaves the admin bots, which it knows by the e-mails of the
  secrets' `global.zuliprc` and `bots/*.zuliprc`, never by name. It reads no roster, keeps none
  of the new keys, and deactivates, deletes and unsubscribes nothing.
  - Its dry run lists each bot it would regenerate or leave. It names apart, under `look at:`,
    a bot unlike those zab makes. Under `WARNING:` it names a bot named like an admin bot whose
    e-mail no secrets file holds, and a bot a secrets file names that isn't named like one,
    which makes it exit 1 until the file is put right or the bot given back its name.
  - A failure partway is a `FAILED:` line and exit 1. A second run is safe.
  - BOOTSTRAP §13.3's step 6 is now this pass, in place of a roster run per workshop.
  - In §17's step 7 the pass runs first, then each workshop's `!provision zulip all`, which
    writes the bots' new keys to `out/` and regenerates nothing. It replaces a roster run by
    hand, which took a retired row too and so never exited 0 in a workshop with one.
  - That plan names a row it refuses, and skips it. The row loses its agents until a deployer
    rebinds it (ADMIN §2.5).
- **After a compromise, the runbook says what the pass over every bot leaves to the plans after
  it** (#1489; BOOTSTRAP §13.3 step 6, §17 step 7; ADMIN §1.7). A bot's owner can change its
  name and its e-mail, and the plans find a row's bots by name: nothing in the pass or the plans
  detects a bot that the provisioner's old key changed, or made, to pass for a row's. Only its
  user ID says which bot it is.
  - BOOTSTRAP §13.3 step 6's end rule now takes a run that failed on a bot only once that run
    printed its last line and no warning that ends `The pass exits 1 until then`, and each bot
    it failed on had a new key by hand since.
  - After a regeneration Zulip refused, the warning for a bot named like an admin bot that no
    secrets file names says its key is unknown, new or not, no longer that its new key is saved
    nowhere.
- **A `!rollout` never replaces a VM's working key files by a damaged one** (part of #1489), as an
  edit by hand, or a `!provision zulip` killed at its write, may leave in the workshop's `out/`.
  The row failed only once both files were on the VM and its bridge was restarted: with a file
  that doesn't parse both bots were down, with a blank key that bot. The row is now refused before
  any file goes to its VM, in the plan's dry run too, in the reader's words and never the file's
  text: `…/out/alice/codex.zuliprc: the key in [api] is blank, or holds a space`. `!provision
  zulip hold alice` writes the file again. `push_config.py` run by hand still does the other rows;
  a plan is refused with the row named, as for a key file that isn't there.
- **A `!rollout` gives the waker a row's new keys too** (#1489). The waker holds copies of the bots'
  Zulip keys, and only `!waker on` wrote them: a row whose bots got new keys after it couldn't be
  woken until someone sent `!waker on` again. A rollout now begins with `push_waker.py --refresh`,
  which copies the keys of its rows whose waker is on. It turns no row's waker on. A row whose VM
  is no longer its own, or whose participant was rebound, or bound to their Zulip ID since its
  last `!waker on`, is left as it is, with a line `not refreshed: …`: it needs a `!waker on`.
  - **A rollout that copies a row's keys restarts the waker once.** One waker serves
    every workshop on the server. It stops within 30 seconds, starts again about 5 seconds later,
    and catches up: a message sent meanwhile still wakes its VM, a little later. The catch-up
    goes back 5 minutes and 100 messages a bot at most.
  - **A run killed among its writes** may leave a row with one new key and one old. The next
    rollout, or `!waker on`, copies both again. Every run that writes the waker's directory, `!waker
    off` too, first removes the temporary copy of a key that a killed run may have left there.
- **`!waker on` never gives the waker a bot's key file that no client can use** (part of #1489), as
  an edit by hand, or a `!provision zulip` killed at its write, may leave in the workshop's `out/`.
  Such a file was copied and reported as a success. One that doesn't parse, or lacks a line, then
  stopped the workshop's waker; one with a blank key left that bot alone without wakes. The plan is
  now refused, with the row, the file and what is wrong with it, never its text: `waker deployment
  refused: alice: …/out/alice/codex.zuliprc: the key in [api] is blank, or holds a space`. Nothing
  is written, for any row, and the waker keeps the copies it has. `!provision zulip hold alice`
  writes the file again.
  - A key file that can't be opened is refused before anything is written too. Before, the other
    bot's new key could be copied first.
  - A `!rollout` leaves the waker's copies of such a row as they were, as before; its line
    `not refreshed: alice: …` now says what is wrong with the file, not only that it is malformed.
- **A `!rollout`'s first step waits for AWS credentials that come late,** as the other scripts do
  (part of #1430): one slow answer of the server's metadata service no longer stops it with
  `EC2 can't be read: NoCredentialsError`.
- **The admin scripts refuse a zuliprc that no client can use** (part of #1489): one whose e-mail or
  key is blank or holds a space, or whose `site` is no server's address, such as one with a port
  that isn't a number. The refusal names the file and what is wrong with it, never its text. Before,
  a script took such a file and failed at its first request to Zulip. No command of zab writes one:
  only an edit by hand makes it. Every other `site` is read as before, with a `/` at its end, a port
  or a path. For a participant's bot whose file doesn't read, `!deactivate-bots` and `!retire` now
  fail the row in the same words and leave the bot, and `!provision zulip hold` for the row writes
  the file again. Before, they could say `absent`, a success, with another account's bot active.
- `!roster retag alice` corrects the tags that say whose a VM is (#1522): `participant=alice` and
  `Name=ws-alice` on the VM that alice's row names, its volumes and its Elastic IP, as `launch.py`
  sets them. Until now a VM with another tag, a login from before slugs, say, needed a deployer's
  AWS commands, and `!protect`, `!teardown`, `!retire` and the waker didn't take it as alice's. The
  VM is the one of the row's `instance`, or, for a row without one, the VM at its `ip`, only if its
  `host` names that VM's present tag or the tag is the slug already. A VM not shown to be that
  row's alone is refused: tagged as another row's or a spare's, named by another row or a spare's
  record, without a `participant` tag, outside the workshop's scope tags, with a volume on another
  VM too, or with a second VM tagged as the row's. The plan takes two approvers, or one global
  admin, and the phrase `retag alice`; with every tag right already the bot answers `☑`. ADMIN
  §3.3 and the upgrade notes send it where they had blocks for a terminal. It runs
  `adopt_spare.py` with a new flag, `--retag`; the server's role needs no new permission.
- **The admin bots read a run of spaces between a command's words as one space** (#1533). Zulip
  shows two spaces in a row as one, and the bots refused them with `❌ separate the words with
  single spaces`, which nothing in the message showed. Every command they read, in a channel,
  after their mention or by DM, `!approve`'s phrase and `!roster import`'s line with its link
  included, now takes any run of spaces between two words, and at the line's end, as one. The
  plan, its approval line, its result and its hash are the single-spaced command's. A quoted
  value keeps its own: a channel's name in `channel="…"` still has single inner spaces, and a
  gift step's text in `gifts_step="…"` keeps what admin.toml's loader takes, and the name in
  `!roster import`'s upload link its own. Any other white space after the `!`, such as a tab or
  a no-break space from a paste, is refused in words that name it, ``❌ separate the words with
  ordinary spaces: the command has a tab, a no-break space or other white space``, where the
  refusal named an unknown command or another word. It is never read as a space: where Zulip
  shows a space, no white space can make another command, row or value than the sender sees.
- **`!roster add other-slug` gives a row to someone `!roster sync` left out** (#1534; ORGANIZERS
  §3.1, ADMIN §3.1a), named by the slug on their `o` line, their row in the other workshop: an
  organizer who wants a test VM in the new workshop, or someone who is to have a second VM. The
  row is the one a sync gave them before, its slug from their name and unique on the server,
  which `!roster rename` changes before anything is made for it. The plan, one approver and no
  phrase, is the sync's `+` line for them, then `; their VM in <ws> (<slug>) stays theirs`, and
  the sync's `next, …` line. The script finds the person again at each dry run and at apply,
  never from an earlier plan, and refuses, with `nothing written`, a slug of this roster, a
  person with a row here already, and a slug that leaves nobody out now; an apply whose row is
  no longer the approved one is refused too. ORGANIZERS §4.1 and the setup runbook's step 19 say
  `!roster add` first for a late joiner who was left out, since `!adopt-spare` takes no other
  workshop's slug, and ORGANIZERS §3.8 gives the announcement a sentence for those people. Admin
  e2e A22 takes the left-out path where e2e's roster records a VM for `zab-tester2`.
- **`!roster sync` gives no row to a subscriber who has a VM in another workshop** (#1534;
  ADMIN §3.1a, ORGANIZERS §3.1). A new subscriber whose Zulip user ID is on a row of another
  workshop on the server that is not excluded and records a VM (an `ip` or an `instance`) keeps
  that VM and gets no row here. Before, they got a row with a suffixed slug (`<name>-2`), which
  organizers then removed one by one. The plan names each on an `o` line of their own, after the
  `+` lines, with that row's slug and workshop and, when it has one, its `keep_until`; the
  summary line counts them last (`…, 5 unchanged, 1 with a VM elsewhere`). A sync whose only
  news they are ends `nothing to change: every subscriber has a row here or a VM in another
  workshop, and every row is theirs`, and an apply that would add someone whose VM there ended
  after the plan is refused, as for any other change. A row of theirs elsewhere with no VM
  (provisioned only, torn down or retired), excluded there or without their ID leaves no one
  out, and another person's row and a retired slug still give a suffixed row: once no other
  workshop has a VM of theirs, the next sync adds them. `!roster add <slug>` gives them a row
  all the same. Rows already in a roster are unchanged.
- **`!stop all` and `!start all` no longer send you to another region for a row with no VM**
  (#1536; ADMIN §3, action 6). In a workshop outside us-west-2, `power.py --all` listed a row
  with no VM, such as one `!roster remove` excluded before the launch, as `skip <slug>: its VM
  is in us-west-2, not <region>`: it read the row's empty `region`, which only the first
  fleet's VMs have, before it looked for a VM. A row with no `ip` and no `instance` is now
  told so first, in any region: `skip <slug>: excluded from the roster (!roster remove), no
  VM` for an excluded row, and for any other `skip <slug>: no ip in the roster (no VM yet)`,
  the words the workshop's own region already printed. `--only` refuses such a row in the
  same words. A row with a VM in another region, recorded or the first fleet's, reads as
  before, and the counts are as before: a row with no VM is no failure.
- `!roster sync` says on a new row's line when its person hides their address from the key that
  reads the channel. What it writes is unchanged. ORGANIZERS §3.1 gives the line's bracket, and
  what to compare when the roster also has rows from a CSV; ADMIN §3.1a gives when the bracket
  is printed (#1538).
- **Every VM is told the Lean version it has, from the VM, whatever release is rolled out to it**
  (part of #1539, ahead of the image's move to Lean v4.36.0). The agents' instructions, which
  every rollout sends every VM, and the participants' quickstart name no Lean or Mathlib version
  any more: the instructions send the agents to the Lean entry of their tools section, made from
  the VM's own `/etc/zab/tools.json` as `!tools` is, and to `lean --version` in
  `~/lean/workspace`; comparator "on one Lean version only: the one its entry in the tools
  section above names" or, without one, the image's `comparator-run` in its first three lines.
  Before, the next image's pins would have told the agents on every older
  VM that it had the new version. The quickstart says `!tools` shows the version ("where it lists
  no Lean, ask an agent"). The Oct 9 image's list, which a rollout installs where an image has
  none, goes only to an image built before the images' own lists, never to a later one that lost
  its own (`tools: left alone: this image writes its own list
  (/usr/local/share/workshop/tools.toml)`), and its comparator entry names v4.34.1.
  `lean-project`'s note on a project it can't link names every shared copy, "the shared copies
  are …", where a VM has more than one.
- **A command sent as code with a tab or a no-break space right after its verb gets the hint**
  (#1543), `❌ not run: your message is formatted as code, …`, as one with a space there does: the
  bot read the verb up to the first space only, and left such a message unanswered, while its
  plain resend gets `❌ separate the words with ordinary spaces: …` (#1533). Nothing else changes:
  the hint still answers only a message that is, whole, one command formatted as code.
- **A row that keeps only its host no longer reads as having a VM** (#1545; ADMIN §3.1, §3.1a,
  ORGANIZERS §3.1). A teardown, `!retire`'s included, keeps a row's `host` so that its slug goes
  to nobody else. As before, `!roster import` refuses to remove or rename such a row,
  `!roster remove` and `!roster rename` refuse it, and `!roster sync` keeps it when its person
  leaves; they now say `<slug>: keeps its host (<host>), with no VM in the roster` where they
  said `has a VM (<host>)`: what the roster records, since its VM may still be there. The
  last three name its end `!retire <slug> unsynced, unless retired already: approve it only
  if its plan finds no VM for <slug>`, since `!retire` takes such a row only `unsynced`, and
  that plan ends unsynced any VM it finds with the row's tag. The import's
  refusal for a row with a VM and its `host` no longer says
  `tear it down first`, since the teardown keeps the refusal: it says `…, after a teardown too,
  so that its slug goes to nobody else; keep it in the CSV, under its slug, and send !roster
  import again`, and its refusal of a region change says to leave the cell empty.
  `!roster import` still doesn't read what is named after a new row's slug, as the
  sync does; ADMIN §3.1 says why.
- **`!stop all` and `!start all` are the rows with a VM** (#1550; ADMIN §2.5, §3 action 6;
  ORGANIZERS §1.2, §3.7), as `all` of `!protect`, `!trust-fix`, `!waker on`, `!final-sync`,
  `!export` and `!uninstall` already was. A row without one, not launched yet or torn down, was
  among the plan's targets and counted in its phrase `stop <n>`, while `power.py` skipped it: a
  workshop whose rows had no VM got a plan whose dry run said `nothing to do`, offered for
  approval. Such a row is no target now, so `<n>` is the number of VMs the plan names, one
  already stopped included (its dry run's `unchanged`); the dry run still lists the row as
  `skip` where the bot passes `power.py --all`, as when no row retired or excluded keeps a
  VM. A workshop with no VM at all gets no plan: ``❌ P-n refused:
  !stop: `all` names no row with a VM (an ip or instance in the roster), so nothing runs; nothing
  was done``. A row with no VM recorded for another region no longer refuses the whole plan.
  Named, a row with no VM is refused as before: by the plan's dry run, or by the bot for one
  recorded for another region, excluded or retired. Beside an excluded row with a VM, which
  only a launch by hand gives, a `!stop all` of at most half the fleet's VMs takes no phrase,
  as for rows named: the rows without a VM no longer make one.
- **A row with no VM says so, in the scripts' words too** (#1550). `power.py` lists a row whose
  `host` is kept, as a teardown keeps it, as `skip <slug>: no ip in the roster (no VM recorded,
  its host kept)`, no longer `(no VM yet)`. `launch.py` and `admin_common.Addresses.shared`
  (through `--start-stopped`) no longer say `its VM is in <region>` of a row with no `ip` and
  no `instance`: `launch.py` reads `no VM yet, recorded for <region>; rerun with --region
  <region>`, or `no VM in the roster, its host kept, recorded for <region>; rerun with
  --region <region>`; in a roster that names a VM by its instance, `--start-stopped` refuses
  the row as `no VM in the roster (no ip or instance)`, with `, recorded for <region>` where
  it records another. A row with a VM reads as before.
- **A rollout of `all` that leaves rows out no longer makes the others' shared setting the
  workshop's, and its plan says so** (#1559; ADMIN §2.8; ORGANIZERS §2.4, §3.5). A done
  `!rollout VERSION all` that didn't name one of the five settings kept since 0.2.24 (#1147:
  `steer`, `multi-party`, `raw-log`, `unmentioned`, `claude-effort`) gave the workshop the value
  that every row it reached had, or cleared the workshop's where they all followed the default.
  `all` leaves out a row with no VM and an excluded one, so a value named for one row alone,
  rolled out before the others were launched, reached every VM launched or adopted later; and a
  `multi-party=off` that an earlier `all` had set could be cleared by one row that had missed
  it. Now, when `all` left out a row that is still in the workshop (one with no VM, or an
  excluded one that has a VM), such a value becomes the workshop's only if the last rollout of
  `all` to name that setting asked for it, as in the bare retry of an `all multi-party=off` that
  failed; otherwise the workshop's stays as it was. With no row left out, nothing changes.
  **What it costs:** a setting changed row by row, never with `all`, isn't passed on to a later
  VM while a row is left out, the kill switch `multi-party=off` included. **The plan says so
  before you approve it:** right under its first note, a line `**Not passed on** (#1559): …`
  names each such value, what a VM launched or adopted later gets instead, and the command that
  passes it on, such as `!rollout VERSION all multi-party=off`. Where the workshop so keeps a
  setting that the release rolled out doesn't have (`unmentioned` before 0.2.19), another line
  says that `!adopt-spare`, or a bare `!rollout` of a VM launched later, is refused. **After the
  upgrade,** no workshop's recorded settings change: a rollout recorded before it is read as it
  was then. `!status all`'s last line, **A spare gets**, shows them, and `!rollout VERSION all
  <setting>=<value>` corrects one, for every row it reaches too.
- **A VM that `!launch` gives to a row that had one before starts from the workshop's settings**
  (#1559; ADMIN §2.8, §3 action 4; ORGANIZERS §3.5, §4.1), as one from `!adopt-spare` does. Of
  the five settings kept since 0.2.24 (#1147: `steer`, `multi-party`, `raw-log`, `unmentioned`,
  `claude-effort`), such a row kept its earlier values: torn down, then launched again after a
  `!rollout … all multi-party=off`, it came back with multi-party on. The launch now drops the
  row's record, and its first rollout gives it the workshop's. A value named for that row alone
  must be named again in that rollout: the launch's plan says so, and lists each such value. A row
  whose VM is still there keeps its settings. **After the upgrade,** this holds for each `!launch`
  that the new server applies. A row launched again before the upgrade still
  has its earlier values, rolled out since or not: `!status <slug>` shows them, as not confirmed
  until a rollout has written them, and naming a setting in its rollout changes it.
- **`launch.py` says `no VM in the roster yet`** (#1559 item 7) of a row never launched that is
  recorded for another region, where it said `no VM yet`: the row can have a VM that the roster
  doesn't record.
- **`!rollout VERSION all` and `!idle-stop N all` are the rows with a VM** (#1559; ADMIN §2.5, §3
  action 4; ORGANIZERS §1.2, §3.5, §4.2), as `all` of `!stop` already was (#1550). A row without
  one, not launched yet or torn down, was among the plan's targets, and `push_config.py` failed
  it (`no IP address for '<slug>' in the roster …`), so the dry run failed and the plan was
  refused: one such row kept `all` from working. It is left out now, of the plan and of
  `<n>` in the phrases `rollout <n>` and `idle-stop <n>`, and of `!rollout VERSION
  every-workshop`'s count. A workshop with no VM gets no plan: ``!rollout: `all` names no row with
  a VM (an ip or instance in the roster), so nothing runs``. The settings kept since 0.2.24
  (#1147) follow: a row without one keeps the record it had. Named, such a row fails the dry run
  as before.
  **After the upgrade,** a `!rollout` or `!idle-stop` of `all` no longer tells you of a row whose
  VM is missing: `!status all` does.
- **A row with no VM is said to have none when its `region` is another's** (#1559 item 1; ORGANIZERS
  §3.7). The bot refused it with `a selected row's VM is outside this workshop's region
  <region>`; it now reads `<slug>: no VM in the roster (no ip or instance), recorded for <its
  region>, outside this workshop's region <region>`. A row with a VM reads as before.
- **`!roster import` warns of a new row's slug that a bot or a sandbox is still named after**
  (#1561; ADMIN §3.1, ORGANIZERS §3.1). Its plan gives each such row a line under the counts,
  `warning: <slug>: a bot named Codex · <slug> exists: !provision zulip may give it to a row with
  the slug; if it is not theirs, reject this plan and give the row another slug`, or the same for
  a key in the workshop's `out/` or a `#<slug>-sandbox`, and refuses nothing, so that a roster
  made again for the same people can get their bots back. It is the rule by which a row taken
  out or renamed is warned of a bot or a sandbox found by name alone. A row warned of for a bot
  or a sandbox alone, once imported, can still be taken out by a CSV only until the first thing
  is made for it: its `!launch` (the roster keeps its `host`, after a teardown too) or its
  `!provision zulip` (a bot's key in `out/`, its `zulip_channel_id`), whichever comes first,
  holds it from then on. One warned of for a key in `out/` is refused from its import on, so
  reject its plan unless the key is theirs. The plan's dry run makes three Zulip reads for it,
  `GET /users`, `GET /bots` and `GET /streams`, with the provisioner's key, and a read that fails
  gives one warning in place of these lines.
- **`!roster import` keeps a row for which `!provision zulip` wrote a bot's key or recorded the
  sandbox, as `!roster remove` does** (#1561; ADMIN §3.1, ORGANIZERS §3.1). A CSV that leaves
  out or renames a row whose bot's key is in the workshop's `out/`, or whose `zulip_channel_id`
  is recorded, is refused, nothing
  written: `<slug>: its codex bot's key is in out/<slug>/: removing or renaming it is refused, so
  that no new row with its slug may get its bots and sandbox; keep it in the CSV, under its
  slug, and send !roster import again`, in the words `!roster remove` and `!roster sync` use for
  the same hold. Before, such a row was removed when it had no VM and nobody on Zulip, which
  freed a slug whose bots and sandbox `!provision zulip` may give, by name, to the next row with
  it. For someone who will not come, keep the row and `!retire <slug> unsynced`. A bot or a
  sandbox found by name alone, with nothing recorded for the row (a leftover of the slug's
  earlier life, or of a provisioning run cut short), doesn't hold it: the row goes, as before,
  with a `warning:` line under the counts, where `!roster remove` and the sync keep it. The bot
  now passes `--out-dir` to `roster_import.py`, which requires it, as `roster_sync.py` does. The
  warning's names are read with the provisioner's key, `GET /bots` and `GET /streams` once, and
  a failed read refuses nothing; a refusal for a check that fails says `cannot check its bots'
  keys, VM, address and login`.
- **`!roster remove`, `!roster rename` and `!roster sync` name an end that works for a held row
  that was never launched** (#1587; ADMIN §3.1a, ORGANIZERS §3.1). For a row with bots, a sandbox
  or a repository and no VM in the roster, they named a plain `!retire`, which refuses such a row.
  They now name `!retire <slug> unsynced, unless retired already (no VM in the roster: any VM its
  plan finds with its tag goes too, unsynced)`. A row with a VM, and one that keeps only its host,
  get the words they had, and `!retire` itself is unchanged.
- **Where the server can't read a workshop's `out/`, the roster commands say who repairs it, and
  such a slug is never taken for a free one** (#1587; ADMIN §3.1a, ORGANIZERS §3.1). A departed
  row whose keys can't be read, and the refusals of the sync, `!roster remove` and
  `!roster rename`, now end `a deployer repairs out/ on the server first, then request … again`,
  where the sync's said only to request it again. A departed row that can't be checked, for this
  or because EC2 can't tell, no longer has `!retire` named as its end: it may hold nothing. A new
  row's slug whose `out/<slug>` is a symbolic-link loop read as free, and `!provision zulip` then
  had nowhere to write its keys: `!roster sync` and `!roster add` now pass over it to the next
  suffix, and the `+` line says `<slug> counts as taken: out/<slug>/ can't be read (…), which a
  deployer repairs on the server`; `!roster rename` to it is refused. With an `out/` that can't be
  searched, `!roster add`, and a sync with a row to add, are refused with the reason, where the
  script ended in a traceback.
  **Upgrade note:** a script or a runbook that matches `its end is !retire's` or `(!retire)` for a
  row with no VM, or `request !roster sync again`, reads the new words.
- **`!roster sync` says when another Zulip user has a row's old e-mail now** (#1587; ADMIN §3.1a,
  ORGANIZERS §3.1). Under the line that names the rows with a VM whose e-mail it replaces, a
  second one, `old e-mail held now by another Zulip user: alice. …`, names those whose old
  address an active user has, as far as `zab-provisioner` sees: that account may drive the row's
  agents and wake its VM until ORGANIZERS §3.3's sequence, and once the plan is approved
  `!provision zulip` no longer refuses the row for it. The line gives neither the user's name nor
  their ID.
- **A bot's key in `out/` that the server can't read refuses a row's removal, by any path**
  (#1587; ADMIN §3.1, ORGANIZERS §3.1). `!roster import`, `!roster remove`, `!roster rename` and
  `!roster sync` read a row's keys in `out/<slug>/`, or in the legacy `out/<login>/` when
  `out/<slug>/` is missing and the login differs from the slug by case alone, and now take any
  error but a missing path as records they can't read: a symbolic-link loop, a file where a
  directory goes, or a directory they can't search, on either directory or on a key. Before,
  a loop or a file there read as no key, so a CSV could take out a row whose keys were in the
  other directory, and the sync remove it. Now the import
  refuses, nothing written, `<slug>: removing it: cannot check its bots' keys, VM, address and
  login: [Errno …] …`; `!roster remove` and `!roster rename` say `refused: <slug>: what it holds
  can't be checked: …`; the sync keeps the row and says so. Only a hand on the server makes such
  a path: ask a deployer to repair `out/` there, then send the command again. A new row's slug
  with such a path gets a `warning:` line, never a refusal, as before.
- **`!roster sync` keeps a row's e-mail to its person's address in Zulip,** as it keeps the name
  (#1629; ADMIN §3.1a, ORGANIZERS §3.1). It wrote the e-mail once, when it made the row. Now an
  address that changed, or that `zab-provisioner` sees where the row had Zulip's placeholder, is a
  line of the plan, `~ alice: e-mail "…" -> "…"`, and the counts end `, 1 with a new e-mail`; it is
  part of what is approved. A hidden address, or one the scripts refuse, never replaces the one
  the row has. An address that another row still has changes neither row, says so on an `=` line,
  and never refuses the sync. Approving writes the roster alone: git's `user.email` is set at a
  VM's first boot or a spare's hand-over. A line near its end, `new e-mail, with a VM: alice. …`,
  names the rows whose VM and waker may still admit whoever holds the old address, until ORGANIZERS
  §3.3's sequence (#1459). ADMIN §3.1a says why no plan line links a row from a CSV to a
  subscriber whose address the key can't see, and what organizers do instead; ORGANIZERS §3.1
  says what to compare for such a row without a name (#1558).
  **Upgrade note:** the first `!roster sync` after the upgrade may show `~ …: e-mail` lines for
  rows made earlier, whose participants have since changed their address or let moderators see
  it. Approve it; for a row the `new e-mail, with a VM` line names, send §3.3's sequence too.
- **A script's table no longer ends its lines in blanks** (part of #1648). Its last column was
  padded, so one row's long note made every line as long, and a result's post in Zulip, which shows
  the last 4000 characters of a long one, held fewer rows.
- **`push_config.py --uninstall` (`!uninstall`, `!retire`) removes the sentinel's unit only where it
  is zab's own file** (#1648): a regular file, no link and with no other link, that begins with
  zab's marker. A FIFO under its name held the uninstall until its 180 s were out, and a link or a
  hard link to a file with the marker was taken for zab's and removed. Now each is left as it is,
  and its sentinel, if one runs, and a row that is `ok` says so in a note:
  `zab-sentinel.service left: …`. For a linked one the row fails with the refusal of `zab service
  uninstall`, which names it: `uninstall refused, this unit's file is linked: stop it, remove the
  file, retry: …`. (On a VM still on 0.2.26 or older, that command itself removes a linked unit
  whose target has the marker.)
- **`zab setup-repo`'s last words on a clone without files, and on an empty repository** (#1718). A
  directory whose `.git` has no index is now said to be that, `has no git index (an unfinished
  clone, or nothing added yet)`, since `git clone --no-checkout` leaves one too. On a repository
  without a commit, by hand, the failed test push says to commit and push first. With `--yes`, a
  refused deletion of the test branch is tried again, as the push is, for about half a minute.
- A rollout's row whose Codex package a process still runs, changed, says to stop the Codex daemon
  where `~/.local/bin/codex` is npm's or a wrapper (#1413), in place of a rollout of `the release
  its link names`, which there is none of.
- **`zab setup-repo` after a clone that was cut short, and with a new key for an old checkout**
  (#1718; SPEC §13.1). A clone killed at its 600 s limit left a `.git` without a commit, which every
  later run took for a checkout, to fail at the test push; one whose files didn't fit on the disk
  even passed it, with files missing. Now this run and the next say that it is unfinished, and to
  remove it, if nothing in it is needed: nothing is removed by itself, since it can't be told from
  what someone else put there.
  The test push is tried again as the clone is, for the same two refusals and as long: where the
  checkout exists, as after a deleted deploy key, it is the new key's first use. The advice to add
  the deploy key again comes only where the key is the reason, no longer without a network, `zab
  preflight`'s too. What GitHub says is reported before ssh's complaint of another key file. A path
  through a symlink (`link/../x`) is recorded for `zab preflight` where git put it.
- **A repository whose clone fails says why, and a refused one is tried again** (#1718; SPEC §13.1,
  `zab setup-repo`, which `!provision repos` runs on each VM). A failed clone was reported with the
  first line of git's output, `Cloning into '…'...`, whatever the cause. Now the row quotes the line
  in which git, ssh or GitHub names it, such as `git clone failed: ssh: Could not resolve hostname
  github.com: …`; so do a failed test push and its deletion, `zab preflight`'s too. With `--yes`, as
  `!provision repos` runs it just after it registers the key, a clone that GitHub refuses for its
  key, or because it sees no such repository, is tried again 5 s after each refusal, no try
  beginning more than 30 s after the first. Any other failure ends at once, and so does a refusal
  when a person runs the command by hand without `--yes`, which then says to add the key. The
  command runs on the VM, so the VM must have the release, from its image or by a rollout.
- **A VM whose tag is one row's slug and the login that another row's `host` records is never taken
  for the first row's** (#1760). A VM launched before slugs is tagged with its participant's login;
  where that is another participant's slug, the scripts took it for the other's. `!teardown` of the
  other row could end it, with the two rows' `instance` cells swapped or with the VM's own row
  naming no VM, and `!launch` of a row without a VM recorded it as that row's. `!teardown`,
  `!protect off`, `!retire`, `!start`, `!stop`, `!grow-disk`, `!waker on`, `scan_hosts.py --rekey`
  now refuse it for that row, as a VM that two rows name, and so do the scripts that connect,
  unless no row names its VM by an `instance`: they read no EC2 then. `!launch` fails both rows
  and gives neither a VM, and `!adopt-spare` gives neither a spare. The refusal names both, for a
  deployer to correct. The login and the slug are compared exactly: `Alice` isn't `alice`.
- `!teardown`'s plan begins with `check i-…` for a VM with a row's tag that no row names, while
  that row names another (#1760): a stray, or another participant's. It ended such a VM without a
  word.
- A rollout's or an `!adopt-spare`'s apt source step (`apt_repair.py`, #947) waits up to 2 minutes
  for dpkg's lock, trying again every 2 s, and its line says so when it waited more than 5 s
  (#1779). It failed at once, so that a late joiner's `!adopt-spare` ended there when the spare,
  just started, was still running a package job of its own. Past the 2 minutes, the source stays
  for the next rollout, and the row notes it, with dpkg's own words, the lock and the PID that
  holds it, and that process's name; it doesn't fail, so an `!adopt-spare` goes on, and its
  second rollout step tries again. A trust fix still fails on it (`FAILED: apt: …`). Another
  failure of `apt-mark` still ends the step at once, now with its first error line, the cause, and
  not `Executing dpkg failed. Are you root?`.

**Deploying**

- **The maintainer's publication checks the export's Python first** (#1179; BOOTSTRAP §13.4).
  The release's export could refuse after its tag was signed: one test of its offline suite
  makes a venv with pip, as the files host does, on the Python 3.12 that uv gives the suite.
  On an Ubuntu 24.04 machine with no uv-managed 3.12, that is Ubuntu's own, which has no
  `ensurepip` without `python3-venv`. `upgrade.py --publish` now tries it at the end of its
  preflight, before the review and any signature, unless the export is done already. First
  `uv venv`, with the suite's environment, which picks the interpreter as the suite's `uv sync`
  does. It runs from a scratch test-tree beside the public clone, as deep as the export's, so
  that a `uv.toml` above the export's test-tree applies to it too, and a relative uv path
  resolves as there (#1187); its venvs go under `$TMPDIR`, as the export's do. Then that venv's
  `python -m venv` and `pip --version` in the new venv, with the environment the test gives
  them. A step that fails stops the run with the fix, `sudo apt install python3-venv`. The
  release's own `tools/publish/export.py` checks the same before its suite, for an export run
  alone. `upgrade.py` runs from the previous release's copy, so its check first acts when this
  release's copy publishes the next release. The export runs from the new release's own copy,
  so its check acts from this release's own export on, after the signature but before the
  suite.
- **The maintainer's publication checks where the public clone pushes** (#1177; BOOTSTRAP
  §13.4). `upgrade.py --publish` pushes the release with `git push --atomic origin` from the
  public repository's clone. That sends it to every push address of `origin`, and the
  read-back from the public repository passes whatever else got it. The preflight read one
  value of `remote.origin.pushurl`, or the fetch address, and only to decide whether to check
  `gh`'s `workflow` scope. Now, before the review, and again right before the public push, it
  reads every push address as the push finds them (`git remote get-url --push --all origin`,
  with your git configuration and its `pushInsteadOf` and `insteadOf` rewrites) and stops
  unless there is exactly one. That one, and the address the clone fetches from, must name the
  public repository that the release's own `pyproject.toml` names (`[project.urls]
  Repository`), not just each other: a clone of a writable fork would push where it fetches.
  The fetch address must be that repository's HTTPS address, since the export fetches the clone
  with no SSH agent; the push address may be it too, or, on github.com, its SSH form
  (`git@github.com:owner/repo`). Neither may hold a credential, and off github.com the path
  counts as written, its case and `.git` included. The stop prints each address it recognizes,
  and `(another address: not shown)` for any other, which may hold a credential. `upgrade.py`
  runs from the previous release's copy, so the check first acts when this release's copy
  publishes the next release. Until then, check by hand before the run. This must print one
  line, the public repository's HTTPS address; it prints `(another address: not shown)` for any
  other, which may hold a credential:

  ```sh
  git -C ~/zab-public/repo remote get-url --push --all origin | while IFS= read -r U; do case $U in https://github.com/MathAgents/zulip-agent-bridge.git) printf '%s\n' "$U" ;; *) echo "(another address: not shown)" ;; esac; done
  ```
- **`upgrade.py` ends a command that a signal interrupted as it started** (#1185). SIGTERM
  or SIGHUP sent to the driver after a command's fork, before Python's `Popen` returned, stopped
  the run without passing the signal on: the command went on running, unwaited, after the
  driver's clean-ups. The driver's own ssh-agent, started at that moment, was left running too.
  The driver now holds such a signal until it has the command, then passes it on and gives the
  command its `END_WAIT` as for any other. `upgrade.py` runs from the previous release's copy,
  so this first acts when this release's copy signs the next release, or in a run from this
  release's own copy with `--since`, once its tag verifies.
- **`deploy.sh` tells whether a target checks the plans in flight by its own `deploy.sh`**
  (#1039; ADMIN §2.4 step 6). The laptop half looked only for `src/zab/admin/inflight.py` in
  the target. It now reads the target's `deploy.sh`, whether its server half runs
  `zab.admin.inflight`, and refuses before its prompt a target that has the module without
  that run, or that run without the module (`vX.Y.Z is broken: …`). Only a broken release is
  either: one with the run but not the module was taken for a release without the check, and
  its server half then refused every deploy with `No module named zab.admin.inflight`. The
  laptop half is the `deploy.sh` you run, so this acts from this release's copy on.
- **The maintainer's publication takes the signing key out of the agent while the export runs**
  (#1040; BOOTSTRAP §13.4). The export runs the release's whole offline suite as you, and keeping
  `SSH_AUTH_SOCK` out of its environment doesn't keep it from the agent's socket. `upgrade.py
  --publish` now runs `ssh-add -d` with the dedicated key's `.pub` in the agents it reaches, this
  terminal's and its own, before the export, and stops unless `ssh-add -l` lists the key in neither.
  The public tag then asks for the key's passphrase again, into the driver's own agent, which ends
  with the run. A stop in between leaves the key out, unless your agent is locked (`ssh-add -x`),
  which keeps the key through `ssh-add -d` and can use it again once unlocked. A rerun whose private
  tag verifies asks for the key only for the public tag. A process the suite leaves running, or a
  file it plants, can still reach the key once the public tag adds it back: the removal covers the
  export itself. When the public clone's origin is over SSH because a `url.<base>.insteadOf` of your
  git configuration rewrites the public repository's HTTPS address too, the refusal now names that
  rule and its file, to change before setting origin to that address, which alone changed nothing.
  Where several such rules fit the address, change each, until `git ls-remote --get-url` with the
  public repository's HTTPS address prints that address. `upgrade.py` runs from the previous
  release's copy, so this first acts when this release's copy publishes the next release.
- The export's refusal of a release whose tree holds a CHANGELOG fragment also offers deleting one
  whose entry the section has already, and points to `tools/publish/README.md`'s *When it
  refuses*. That says what "tag its merge" means: with `upgrade.py --publish` the private tag is
  not pushed yet, and its rerun says how to clear it; by hand it is on origin already, and is
  never moved for this. *Each later release*'s step 1 deletes the fragments its merge of the
  last release's branch brings back after `assemble`, and the upgrades runbook's check at `<C>`
  says to delete, not move, such a fragment (#1285).
- **A deploy or a restart of the bots by hand cuts no plan, and needs no `!plans` round before it**
  (#1055, #1298, #1337, #1338, #1356, #1422; ADMIN §2.4 step 6; BOOTSTRAP §6.5, §13.4, §16). In
  0.2.26 `deploy.sh` waited until no plan applied or was approved, and then restarted the bots: a
  plan approved in between was cut, and so were the result and the backup of one that had just
  ended. The restarts by hand asked you to send `!plans` to every bot first.
  - `zab.admin.inflight --hold` now asks the running bot to hold every workshop. From within a
    second, an approval is answered `busy: the bot restarts shortly (ADMIN §2.4 step 6). Nothing was
    recorded: send the approval again after it, …`, and no month-end run, disk growth or
    library-update round starts. The bot says when it is quiet: no plan being planned, approved or
    applying, no result or backup under way, no request or `!status`. The check waits for that, 15
    minutes at most, then lets the restart run, which ends the hold.
  - `deploy.sh` runs it, and so do BOOTSTRAP's restarts by hand (a new region, `release_repo`, a
    replaced secret, and the restart after an in-band upgrade the bot didn't see end).
  - Without a restart, the hold ends 10 minutes after the check's wait. A check that is
    interrupted or gives up withdraws it, and so does a deploy that stops before it has switched
    `current`. One that stops later keeps the hold for the restart by hand: its last line is the
    one command that takes the hold over and then restarts the bot, and the lines before it enable
    and restart the other units as the deploy would have.
  - The hold outlasts a bot that crashes, is killed, or is stopped by systemd itself, as when a
    child runs out of memory: its next start holds again. Only a stop or a restart asked of systemd
    ends it.
  - A second check is refused while one waits or holds. A deploy says that its hold was refused, or
    ended first, where that is why it stopped, and `bot --check` says when the bot can't hold.
  - A bot of a release before 0.2.27 holds nothing: the check then waits for the plans alone, as in
    0.2.26. ADMIN gives the older form for a restart by hand there.
- **`deploy.sh`'s clean-up at the exit reads its state first** (#1374). With bash 5.2, a signal
  that ends the shell (a lost connection, Ctrl-C), acted on just after it forks a command, runs
  the EXIT trap at once, and the trap's first simple command waits for that command and takes
  its status. So the laptop half's check of whether the wheel was due, and the server half's of
  whether it asked the bots for a hold (#1337), could go either way: notes on a wheel that
  wasn't due, or none on one that was; the bots' hold left to its own time, `--plan-wait` plus
  10 minutes from the request (25 by default), rather than withdrawn; or a withdrawal tried
  with no ID, which is refused and changes nothing. Each now reads its state into a variable
  first, and tests it after.
- **A deploy record cut short by a full disk no longer swallows the next one** (#1422; ADMIN
  §2.4 step 6). Every append to `/opt/zab-admin/deploys.jsonl` first ends a last line that has
  no end, so that the cut bytes stay a line of their own: a record cut short, which the bot's
  readers and `deploy.sh --base-signers` skip and the bot copies once into the audit log as
  `unreadable`, or a whole record that lost only its newline, which they then read, and the bot
  copies, as written. Before, the next record joined the cut line, which the JSON readers
  skipped, so a deploy's commit, or a wheel's SHA-256, could go unrecorded, and which the old
  `--base-signers` read took the later record's commit from. The command a failed append leaves
  to paste is that same append, under the deploy lock, and truncates nothing.
- **A fleet wheel's run says what happened, and never takes a failed look for "no wheel there"**
  (#1462, small lines). `deploy.sh --wheel`, and the in-band upgrade's `--build-wheel`:
  - A look for a wheel of that version that fails or is killed now stops the run, `whether … is
    there could not be read, so nothing was placed or recorded`. Before, it read as none there,
    and the wheel in place was replaced.
  - `… is there with other content` now means that the bytes differ. Where the
    wheel there can't be read, the run says `… is there, but its SHA-256 could not be read, so
    it was not compared with this build and nothing was changed` instead. A name there
    that is not a regular file, a link too, is refused unread.
  - Where the wheel is there and its SHA-256 can't be read, `!upgrade-server` stops before it
    installs anything, `… is there, but its SHA-256 could not be read`. Before, it went on, and
    its result could give the SHA-256 of an empty file as the wheel's.
  - A record that could not be made whole is said (`The record of vX.Y.Z's fleet wheel could not
    be made whole, so none was added.`) above `… was not placed`.
  - `!upgrade-server`'s result says `the fleet wheel's run failed (…), so nothing was installed`,
    no longer `was not built`: the run can fail after its build.
  - After a `--with-wheel` deploy whose wheel's run failed, the laptop's one next step is the
    `--wheel` command it prints, which `places it, or says it is already there`.
  - BOOTSTRAP: §13.1 has an entry for a `deploy.sh` upgrade that failed, was cut or was killed;
    §13.4 says what to do after `… is there with other content`.
- **`deploy.sh` records a fleet wheel before it places it** (#1462). It renamed the wheel into
  `releases/wheels/` and then appended its `wheel` record, so that a run cut between the two (a
  signal, a `kill -9`, a power loss), or a record that failed (a full disk), left a wheel that no
  record names, and every documented next step said `… is already there` and recorded nothing. The
  record now comes first, on disk (`sync`) before the rename.
  - A cut leaves at most a record without its wheel, which `!rollout` refuses as `no wheel for
    vX.Y.Z on this server: deploy.sh --wheel first`, and which the same `--wheel` again places,
    recording it once more.
  - A record that fails stops the run before the rename, with `… was not placed: its record, …,
    failed (above). Once its cause is fixed, run the same deploy.sh --wheel, or !upgrade-server,
    again`. So does a SHA-256 that `!upgrade-server`'s build of the wheel failed to read.
  - After a `--with-wheel` deploy whose wheel run failed, the laptop no longer says `only its wheel,
    … was not placed`: it says the wheel `may not be placed, or be recorded and not placed`, and
    gives the `--wheel` command to paste, which places and records it or says it is already there.
  - The server half is the deployed release's own `deploy.sh`, so a deploy of a release before
    0.2.27 still places the wheel first, and may leave one with no record. Such a wheel is refused
    (the workshop scripts' entry on fleet wheels), and the upgrade notes say how to find one.
- **A release once built on the admin server is never built again** (#1464, security; ADMIN
  §1.6). `deploy.sh`'s server half used to remove an existing `releases/vX.Y.Z` and build it
  again in place, owned by `zab-build` until root took it back, under any process that still ran
  from it: a unit not yet restarted after a cut upgrade, then a downgrade (the bot and the
  collector among them, which read the server's secrets), a root helper that resolved `current`
  before a switch, or a cut bootstrap's key pair import. A module imported late in that window
  came from files the build's user could have written. The window has existed since v0.2.4,
  which brought `deploy.sh`; the collector has been in it since v0.2.7.
  - Root now marks a release finished once it has taken the tree back and checked it, in a
    directory of its own, `/opt/zab-admin/built/`. A deploy of a finished release uses it as it
    is (`Using the finished install of vX.Y.Z, <commit>, as it is: …`), after the tree's owners
    and modes, its blobs and the self-checks again. Anything else there is refused, and nothing
    is removed: a tree with no marker (a build killed before its end, or one an older
    `deploy.sh` built) and a marker whose tree is gone included.
  - A deploy that fails or is cut after its build keeps the release, finished, where it used to
    remove it, and the same command again uses it.
  - One version at another commit than the one built here is refused, by the laptop before the
    review and the prompt, by the upgrade's plan helper before a plan passes, and by the server
    half: deploy it from a clone whose tag names the commit the refusal gives. The server half
    alone refuses the other trees, as it reaches its build.
  - The clean-up ends `zab-build`'s processes on every exit, not only during a build.
  - This holds for deploys by `deploy.sh` of this release or later. A downgrade to an earlier
    release runs that release's own `deploy.sh`, which still builds in place.
- **`upgrade.py`'s lines that make the right copy** (#1483, item 21), printed when it refuses the
  copy it runs from, check the tag as BOOTSTRAP §6.5 does: `git verify-tag`'s verdict, then the
  tag object's own name, then its `Good "git" signature for …` line, read from git's stderr
  alone. Before, `tag -v`'s exit status alone made the copy, which a tag signed with an OpenPGP key
  of the deployer's own keyring passes, and the copy then ran on a line of its own, whatever
  `~/zab-<release>` already held. Pasted at once, they are now one chain, which makes and runs the
  copy only after that Good line, and only from a copy at the tag's commit.
- **A review never labels a file it could not read, and a wheel's run says what to do next**
  (#1671, #1462, small lines):
  - `deploy.sh`'s review asks `git` once for all its files' `text` or `binary`, no longer once per
    file. Where `git` doesn't read each of them the review now stops (`… git cat-file did not read
    every file of the changes`), where before such a file was labelled `text`.
  - Where `git` prints nothing, the refusal says it gave `0 answers`, no longer `1 answers`.
  - `… is there, and is not a regular file, so it was not read and nothing was changed`, of a
    fleet wheel's name, now goes on with the next step: move it aside, then run the same command
    again.
  - A file over 64 MiB under a fleet wheel's name is refused unread, with the same next step.
    Before, it was read to its end while the deploy lock was held.

**Images**

- **The image installs no agent plugin** (#1302; DECISIONS D47, `workshop/ami/README.md`):
  `build.sh` no longer installs lean4-skills' `lean4` plugin, for
  Claude Code or for Codex, and its pins `LEAN4_SKILLS_TAG` and `LEAN4_SKILLS_SHA` are gone. The
  smoke tests of `build.sh` and `build_ami.py --smoke` no longer check it, nor warn about Codex's.
  A build on an older workshop image (`build_ami.py --base-ami`), which still has the plugin,
  stops in step 6 with a message, as it does on any other plugin installed for either agent,
  since the build removes none, and when Claude's plugin list or Codex's `config.toml` can't be
  read; Claude Code's own built-in plugins pass. lean-lsp-mcp and the
  other Lean tools are unchanged. The agents' instructions (`agent-instructions.md`) no longer
  name the plugin's commands. A rollout installs that text, so the VMs launched from the images
  of AMI v2 through the Nov 18 one, which keep the plugin (Claude Code's, and Codex's where its
  best-effort install succeeded), are no longer pointed to it either. Removing it from them would
  be a decision of its own.
- **The agents' instructions make the lean4 plugin's cache advice conditional** (#1328;
  `workshop/ami/files/agent-instructions.md`). The sentence that its advice to prime a cache or
  give each worktree its own `.lake/packages` doesn't apply now begins "If the lean4 plugin is
  installed". A rollout installs the same text on every VM: those from the images through the
  Nov 18 one keep the plugin, and those from the January image have none. The sentence goes once
  no VM has the plugin (`workshop/ami/README.md`).
- **`build.sh` checks the installed Claude Code against the pin** (#1328; `workshop/ami/README.md`).
  Step 6, which places the pinned binary itself (#1413), then stops the build, before `build.sh`
  first runs the CLI, unless `~agent/.local/bin/claude` resolves to
  `~agent/.local/share/claude/versions/<version>` and that file's SHA-256 is `CLAUDE_SHA256`, by
  default the pin's in `src/zab/pins.py`. The same check, not the installed CLI's `--version`,
  decides whether to install, and both smoke tests run it again, stopping before `claude` runs if it
  fails. A build with another `--claude-version` needs `--claude-sha256`, its binary's sha256 from
  that release's `manifest.json`: `build_ami.py` refuses the version without it, as it refuses
  another `--codex-version` without `--codex-sha256`.
- **The image's offline `lake build` check removes its scratch project when a hangup cuts its
  build** (#1388, from #1378; `workshop/ami/build.sh`'s `LAKE_FRESH`, `build_ami.py`'s smoke
  check). Its exit trap began with `cd / && rm …`: with bash 5.2, a signal acted on just after
  the shell forks a command (the build's session lost, the builder stopping) runs the trap at
  once, and its first command takes that command's status, so a failing `lake build` stopped
  the chain at `cd /` and left the project in the builder's `/tmp`. `cd /` now stands alone;
  the link to the shared Mathlib still goes before the project, and never what it points to.
- **On a new VM, `claude update` and `claude install` refuse** (#1413; SPEC §8.3). Claude Code's
  managed settings gain `DISABLE_UPDATES=1`, in the image and at the first boot, beside
  `DISABLE_AUTOUPDATER=1`, which stops only the background check. A participant or their agent who
  runs either command gets `Updates are disabled by your administrator. Contact your IT team to
  get the latest version.`, and nothing changes. Claude Code and Codex are upgraded by a rollout
  of a release that names newer versions, as before: it downloads each pinned file, checks it and
  links it itself, and runs neither command. A VM already running gets the setting from
  `!trust-fix`, not from a rollout: until then its row's `claude store` reads `system, current;
  DISABLE_UPDATES unset: would set 1`, or `unset: would set system; DISABLE_UPDATES unset: would
  set 1` on a VM from an image built before #882, and its `check` reads `FAILED`.
- **The image build checks uv's and Miniforge's installers before it runs them** (#1413). uv's
  and Miniforge's installers, each the newest release's, were run as `agent` with nothing
  checked, uv's piped to `sh`. uv is now release 0.13.7's tarball, the admin server's pin, and
  Miniforge (`--with-sage`) release 26.9.4-2's installer, each checked against its SHA-256 before
  anything reads it. `uv self update` no longer works on a VM from the new image: it needs a
  receipt that only uv's own installer writes.
- **Both image smoke tests check Claude Code's install configuration** (#1413): `claude doctor`
  says `Config install method: native` and `Auto-updates: disabled (set by env: DISABLE_UPDATES)`,
  with no install-method warning. `build_ami.py --smoke-only` on an image built before this fails
  the second.
- **`build.sh` installs the pinned Claude Code without running any installer** (#1413;
  `workshop/ami/README.md`). Step 6 no longer pipes `https://claude.ai/install.sh` to `bash`,
  which ran the newest release, `latest`, as `agent` (passwordless sudo) on the builder to install
  the pin, before any check. It downloads the pin's own linux-x64 binary from
  `downloads.claude.ai`, checks it against `CLAUDE_SHA256` before anything runs it, and places it
  as the native installer and a rollout's `agent_clis.py` do: `~agent/.local/share/claude/versions/
  <version>`, with `~/.local/bin/claude` a link to it. It removes any other version kept there
  (from a `--base-ami` builder), checks the link and the file again before the first `claude`,
  and writes the three keys of `~agent/.claude.json` that 2.1.311's `claude install` writes, so
  that `claude doctor` doesn't advise running it. A download with another digest stops the build
  with a line naming both, as `fetch_checked` now does for every pinned download. Step 6's
  plugin check names `claude plugin list`'s last line of stderr when it fails. `build_ami.py
  --smoke` logs why the instance's Claude Code isn't the pinned binary, and passes a smoke stage
  only when it exits 0 with `SMOKE-RESULT 0` as its last line.
- **A build stopped by Ctrl-C, or by a signal to its process group, ends its instance**
  (#1445; `workshop/ami/README.md`, "Build"). `uv run` passes such a signal on, so
  `build_ami.py` got it twice, and the second cut its clean-up short: the builder, its security
  group and its key pair could stay. Now the first signal stops the build and later ones are
  ignored, and the log says near its start which process to `kill`. A build stopped so leaves
  no instance, group or key pair (an image already requested stays), with `--keep` too, which
  keeps an instance after a failure only; its line now says that the instance may have no safety
  shutdown, and then runs until you terminate it. A termination that AWS refuses, as it can for
  an instance just created, is tried again, 12 times in all, 10 s apart.
- **The image build's `known_hosts` path is passed to ssh quoted** (#1445): with a space in the
  temporary directory's path, ssh read other files' keys.
- **`build.sh` installs the pinned Codex at every run, and runs none it finds** (#1413): on a
  reused builder it asked the installed `codex` its version, unchecked. Its downloads go under one
  directory, removed when the script ends, also after a failure; it sets its own umask; and it
  replaces `~agent/.claude.json` whole.
- **`workshop/ami/claude_pin.py X.Y.Z` prints the SHA-256 of a Claude Code release's binary**
  (#1413) once gpg has checked the release's manifest against Anthropic's release key, for
  `--claude-sha256` and for a pin bump. `build_ami.py --smoke-only` with another
  `--claude-version` now needs `--claude-sha256` too, instead of running that image's `claude`
  unchecked.
- **`build_ami.py` checks the builder's host key, and no longer trusts one unchecked** (#1445;
  `workshop/ami/README.md`). Its console read lacked `Latest=True`, so on the builder and the
  smoke instance, both Nitro types, it saw no fingerprints, logged `WARNING console output never
  showed fingerprints; trusting SHA256:… on first contact` after 5 minutes, and went on with the
  key `ssh-keyscan` had read. It now reads the latest output, as `launch.py` does, and logs
  `host key SHA256:… matches the console output` for each instance. A console that shows no
  fingerprints in 61 reads, 15 s apart (about 15 minutes, as long as `launch.py` waits for
  them), now stops the build before its first ssh session to that instance, as a key the
  console didn't print already did: nothing is copied there or run. Each instance's checked key
  is pinned under its ID (`HostKeyAlias`), so that the smoke instance's sessions no longer
  accept the builder's key should AWS give it the builder's address, and the build's ssh and
  scp read no ssh config file (`-F /dev/null`), so that neither `~/.ssh/config` nor the
  system's can add a source of trusted keys, a proxy or an identity: the agent, or
  `--ssh-key-file`, serves the key. `--instance-type` and `--smoke-instance-type` must be
  Nitro-based types, as their defaults are: EC2 serves the latest console output on those only.
- **`comparator-run` gives its systemd unit a name of its own each time** (#1446): a name that
  systemd chooses could be one that another unit of the user still held, and the run was refused.
- **The image moves to Lean v4.36.0 with Mathlib's tag v4.36.0** (#1539; `workshop/ami/build.sh`
  steps 10 and 11, DECISIONS' pins and verification log). `LEAN_TOOLCHAIN` is
  `leanprover/lean4:v4.36.0`, checked by the commit its binary reports (`611c117b`), and Mathlib's
  tag `v4.36.0` by its commit too (`MATHLIB_COMMIT`, `fc4f59e5`): the build stops where the tag
  names another, and fetches Mathlib by the commit, never by the tag, since Lake runs Mathlib's code
  as soon as it has fetched it (#1542). The image keeps one toolchain. comparator is at `865edc14`,
  built for v4.36.0, with lean4export `df81913e` (its tag v4.36.0-rc1) written into comparator's
  manifest and checked after the build; `/usr/local/lib/comparator/LEAN4EXPORT` records that pin and
  the toolchain, and a change of either rebuilds. Lean v4.35 and later ship a `nanoda_bin` of their
  own, which `lake env` puts first on PATH, so `comparator-run` and the build's run of comparator's
  suite name the image's (`COMPARATOR_NANODA`). The smoke project, `tools.toml`'s Lean entries and
  `comparator-run`'s header say v4.36.0, and a test holds them to build.sh's pin. Rehearsed on the
  development machine: the workspace in 48 s from scratch, `.lake` 7.4G, comparator's suite 20/20. A
  VM from an older image keeps Lean v4.34.1, and a rollout tells its agents so, from the VM.
  Comparator itself is deprecated upstream in favour of `lake comparator`.
- **`lean-project` links no project whose manifest names another URL for a package** (#1539).
  Lake v4.35.0 and later compare the URL even at the pinned revision and set the checkout's
  remote, which the read-only shared copy refuses, so Lake would fail there. Such a project gets
  `not linked: … another source for mathlib (kind, URL or directory)` and needs a private copy,
  on any toolchain: on a VM from an older image, a fork of Mathlib at the same commit was linked
  before.
- **`lean-project --repair` says what is linked, and what would link the rest** (#1542). A linked
  project is "already linked to the shared Mathlib (v4.34.1)", its version named, and so is one that
  an earlier release linked and #1539's rule on URLs would not, on Lean v4.34.1, where it works,
  with the package whose URL differs. A project that differs from the shared copy in URLs alone is
  told the shared copy's URLs, which link it in megabytes.
- **A new Lean project builds without Lake's warning about `module`** (#1542). Mathlib v4.36.0 has
  Lake warn about each plain file that imports it, so `lean-project`'s template now sets
  `allowNonModules = true` in `lakefile.toml`.
- **`lean-project my-project` makes a project that builds** (#1676). Where the directory's name or
  `--name` had a hyphen, or a digit before letters, `lean-project` wrote it into
  `lake-manifest.json` as it was, and every Lake command there failed: ``lake-manifest.json:
  name: expected a `Name`, got '"my-project"'``. It now writes Lake's own form, `«my-project»`.
  In a project made before,
  `lean-project --repair DIR` writes the name so and says to commit it; `--repair-all`, which
  runs in each new topic's worktree, changes no file and names that command. A VM that exists
  gets this with a rollout that has `lean-shared`; a default rollout leaves its `lean-project`.
- **`lean-project mathlib` builds, and a URL is refused** (#1676). A project named as a package that
  Mathlib brings (`mathlib`, `aesop`, …) didn't build; its package is now `mathlib-project`. Nor
  did one whose library had the name of another of Mathlib's or its packages' libraries (`cache`,
  `wanted`, `mathlib-test`); its library is now `CacheProject`.
  `lean-project https://…` made a project under `./https:/…`; it now says that it takes a directory,
  as it does for `git@github.com:…` and any other name with a colon, where `lake env lean` doesn't
  find the project's own modules.
- The agents' instructions say what to do when `lean-project --repair` corrected a name: commit it.

**Docs**

- SPEC and ADMIN describe 0.2.27. ADMIN §1.9 is new: needrestart's drop-in and the bots'
  library-update round (#1186).
- ADMIN §2.1 gives the procedure for refreshing settings when VMs run different releases,
  where it pointed to #1222: one rollout per release, naming its rows, with each VM's
  release taken from `!status all`'s `zab` column, and a stopped VM's `?` resolved first. The
  procedure for admin servers before 0.2.24 is now "upgrade the server first", since none
  runs a release that old (#1222).
- ADMIN §1.9 explains the "changed on disk … daemon-reload" warning that
  `zab-admin-restart.service`'s restarts may print after an apt run. Where zab's units are as the
  last deploy installed and reloaded, it is harmless and not caused by zab's files: after any enable
  or disable made without a reload, systemd marks every loaded unit as needing one, and neither
  `--no-warn` nor `--quiet` silences it. The next deploy's reload clears it. After a deploy that
  stopped at its units, the warning is real, and that deploy's message lists the commands to run
  (#1224).
- The files host README's **`broken`** covers two more cases of a rollback's tries (#1260).
  A disk error, `No space left on device` or `Read-only file system`, with
  `rollback-pending`'s `attempts` unchanged after each paste, whether in two pastes' same `the
  rollback failed: …`, an earlier step's error or the helper's journal, means the disk kept the
  try from being counted (full, read-only or out of inodes): stop pasting and put the disk
  right first. Its rename by hand compares `REVISION` with the commit of the release that
  failed: a first install's, from the paste's own line, or, where the status names a plan,
  that `!upgrade-files` update's, from its plan message. It named only the paste's line, which
  a host that has the helper doesn't print. After that rename, an update's release isn't tried
  again, since the helper acts on a request once: a new `!upgrade-files` tries it again, once
  the cause of its failure is put right.
- **What expires during a long keep** (#1238): ADMIN §5.1 lists each key and certificate that
  kept VMs rely on, whether it renews itself, and how to check it against the keep's last day.
  The server's GitHub token and the files host's need a deployer, and only the first is warned
  of. The TLS certificates renew themselves, and the section gives a check that renewal works.
  The Zulip and SSH keys never lapse. ORGANIZERS §5 says that for the 2026–27 season every
  workshop's VMs stay through May, earlier ones included, and how such a keep runs; the
  one-month keep stays the mechanism's default, for later seasons.
  §3.4 says that a GitHub invitation expires after 7 days and that `!provision repos
  invites-only` replaces it, through the keep too.
- **No emSign ECC Root CA - G3 found in Claude Code 2.1.311 or Codex 0.169.1**, the pins of
  v0.2.22 to v0.2.25 (#859; DECISIONS, 2026-12-07).
  A byte search of Claude Code 2.1.311's binary and of Codex 0.169.1's release package, each
  checked against its pin's SHA-256, found none of G3's forms in either, with ISRG Root X1 found
  as the control; streams compressed inside the files weren't decompressed for it. G3's SHA-256
  is in 2.1.311, as the first entry of the CLI's own root deny list (#1328). `build.sh`'s
  comment, `workshop/ami/README.md` and `workshop/admin/README.md` §10 no longer say that the
  pinned Claude Code's bundled roots hold G3: that was 2.1.283, the pin before v0.2.22, which a
  VM keeps until a rollout of v0.2.22 or later. `CLAUDE_CODE_CERT_STORE=system` and
  `ca_env.py`'s check are unchanged.
- ADMIN.md §3's argument lists give `--region RG --scope-tag K=V…` to each step that connects to
  the VMs (`scan_hosts.py`, `push_config.py`, `final_sync.py`, `collect_exports.py`,
  `provision_repos.py`), §1.7's manual path runs those scripts with boto3 and those flags for a
  roster with an `instance`, and §3.3, §6 and §11.9 say how a VM named by its instance is reached:
  where EC2 shows it now, its key pinned under the instance (#917).
- BOOTSTRAP §17 and the compromise's step 5 (`join_server.py` with boto3, the profile, `--region`
  and the scope tags), ORGANIZERS §1 (the quotas), §7.1 (a disk grown over SSH by hand reaches a VM
  named by its instance at the address EC2 shows, its key pinned under it), §3 (`!launch`'s dry
  run), §4.2 (a stopped VM keeps its address only with an Elastic IP), §5 (teardown and `!retire`)
  and §7.2 (a hand-over by hand fills the row's `instance`, and the scripts after it take
  `--region` and `--scope-tag`) and `workshop/aws/README.md` ("The VMs", `launch.py`, stops and
  starts, and the scripts after a launch in another region) describe VMs without Elastic IPs
  (#917). So do BOOTSTRAP §6.4 (the quotas count Elastic IPs only for VMs launched before #917),
  ORGANIZERS §7.2 (the spare's address read from EC2, never from `!console`) and ADMIN.md §11.9;
  ADMIN.md §3.3's recipe for a row with two VMs keeps the one the row's `instance` names, its block
  checking the stray against that instance.
- ADMIN §1.9 names the library replacement a round doesn't see: a package installed anew that
  takes over another's files with `Replaces:`, and leaves the other installed, can log only
  `Install:`, which isn't counted. ADMIN §2.1 sends a plain rollout of a group on 0.2.25 at a
  break, since its bridge restarts can cut a turn started after its plan was read, and has a
  delayed retry read `!status <slug>` again and roll out the release the row runs then
  (#1270).
- ADMIN §2.4 step 6 and BOOTSTRAP §16 say when a bot on 0.2.26 or older drops a replaced secret's
  old value: at its first reload after the install, its loop's, a progress edit's or an apply's
  end's, whichever comes first, not only as an apply ends (#1320). ADMIN §2.7 says the bot and
  the collector reload the secrets whenever one of their files changes, not only `out/`, and
  that the console and the waker have no scrubber: the waker posts fixed texts and, as it
  handles a wake, logs IDs, error codes and exception types. A timing test bounds what 300 kept
  values cost a scrub.
- **Which roots two agent CLIs trust, probed on the test VM** (#1328). Claude Code 2.1.311, the pin,
  and Codex 0.169.1, the pin before v0.2.26, were probed as 2.1.283 and 0.157.1 were for the
  2026-11-06 row. The results are DECISIONS' verification log, #1328's T1 and T2 row (2026-12-07),
  and `build.sh`'s comment, both READMEs, `trust_fix_remote.py`, `ca_env.py` and `aws_common.py`
  point to it. `workshop/ami/README.md` adds three things Codex 0.169.1 did in the probes, with
  `check_for_update_on_startup = false` as on the image: its curated plugin sync at start, which
  attempted to fetch from GitHub, then from `chatgpt.com` after the GitHub attempts failed, with no
  credential present; retries of a failed stream connection despite `request_max_retries = 0`; and,
  in the one probe that logged connection starts, two connection attempts to `ab.chatgpt.com`, 60 s
  apart.
- `workshop/files/README.md`, the files host's bootstrap (#1348): the entry for step 1's stop
  promises the helper's run by its timer only where one runs, and sends a first paste, whose
  timer was never enabled, to start it; *Paste again first*, once the disk is put right, sends a
  first paste whose step 7 met it back to *The timer, after a cut*'s block, and one whose
  `first.py` did, before the helper's units are installed, to paste again; the list of what a
  paste prints says what a read prints while systemd re-executes, `Failed to get properties: …`,
  and what the block then does; and the block's comment says that its reads take systemd's order
  of the properties, and that a paste stops rather than go wrong were it ever to change.
- **The files host's README no longer says that `unshare <repo> <NAME>` revokes every token of
  the name** (#1360; `workshop/files/README.md`, *Live links*). It
  revokes those the share store holds or has recorded, and, since #1386, those its mirror names;
  deleting every share ref on GitHub at the version's commit keeps any check whose fetch comes
  after it from taking it; one that fetched just before may still take it, until its recheck or
  the hourly check. The README's steps (#1386) end with the check to rely on, `shares <repo>` on
  the host: the version's URL answering `Not found` is a spot check alone, since a read of the
  store that fails answers the same.
- **The files host's README says what the update helper logs while the admin server doesn't
  serve its request's URL** (#1360; `workshop/files/README.md`, *Requests are read from step 7
  on*): each run, a minute or so apart, fails with one line, `zab-files-update: the request's
  URL answered …`, `… can't be read: …` or `… took over 30 s`, beside systemd's own, and
  nothing is to be put right while that server is down. Lines that go on while it runs are the
  URL's or its Caddy's to put right, and a success that is no request, an empty 204 included, is
  said otherwise (`… unread: the request is not JSON`). The helper keeps that line at each run,
  with no backoff, which would delay the pickup of an `!upgrade-files` once the server answers
  again.
- **The files host's README: four wordings left by #1358's review** (#1369;
  `workshop/files/README.md`, *The in-band update's bootstrap*). Its note on systemd's re-exec
  names every `systemctl show` read of the block that can print `Failed to get properties`, with
  the line each one stops at, where it stops; the step-1 stop's entry gives the reader a check
  for a timer that doesn't run, `systemctl is-active zab-files-update.timer` saying anything
  but `active`; and *Paste again first* counts a rollback whose first rename was refused among the
  states a paste goes on from, where its run is started first all the same. A prose test ties
  each stop the note quotes to the read it follows.
- **What to do when bash hangs after a Ctrl-C** (#1388, from #1378's review; BOOTSTRAP's
  plans-in-flight list, `workshop/files/README.md`'s `another paste of this block is at work`).
  Rarely, bash 5.2, Ubuntu 24.04's, hangs when a Ctrl-C lands in the few instructions where it
  starts waiting for a command it just started: a bug of bash's (`jobs.c`'s `wait_for` installs
  its SIGINT handler before it saves the one it replaced), which bash 5.3 fixes. The shell then
  spins at a whole CPU, and where an exit trap is set, as in `deploy.sh` and the files host's
  block, only SIGKILL ends it, and its clean-up never runs. `deploy.sh`'s may be its server
  half, which runs under `ssh -t` from a terminal, so that a Ctrl-C reaches it on the server.
  Both places say how to find it (`ps`) and end it (`kill -9`); a paste's shell left so holds
  the block's lock; and before the deploy runs again, `current` says where it was cut: on the
  release before, nothing to undo; on the target, the wheel's own run (its arguments held
  `--wheel`) leaves only the wheel to place, and any other run may have been cut anywhere in
  the units' install and restarts, so the earlier release's `deploy.sh --downgrade` comes first.
- **ADMIN's way out of a hand block that stopped after its check, made exact** (#1422, from the
  hold's reviews; ADMIN §2.4 step 6, BOOTSTRAP §13.4, §16). A block that stopped at `sudo -v`
  installed nothing. The digests are read with `ssh -t`, and a `sudo:` line told from a missing
  file. A matching digest is followed by the file's owner and mode, set where a failed `chmod`
  left them wrong. The staging directory's removal stops at an empty `T`, and `bot --check` ends
  the block as its own tail did. While its staging is there, a secret's block is finished by its
  second line with the same `T` and `F`, never by the whole block, which left the old staging,
  the new secret in plaintext, behind; once that line's `rm` has run, a new secret that is
  itself wrong is staged and installed again, both lines. And `admin.toml` is put back beside
  the file, then renamed into place. A deploy cut by a second signal during its clean-up, whose
  lines may then stop anywhere, is finished by what `current` names, read under the deploy lock:
  the deploy again where it names the release before; where it names nothing (a first bootstrap
  cut before its switch) or the release deployed, it stops there and changes nothing, since a
  child of the cut run, or units, may still run from the release that a bootstrap run over it,
  or a downgrade, would rebuild under them (#1464). A run that ended on its own gives its lines
  whole. The bot's journal line for a hold kept at a stop gives its time as the most it lasts,
  and points to ADMIN before any restart of the bots, where "until a restart of the bot" read
  like the way out ADMIN forbids.
- **BOOTSTRAP §13.3: the spares and the VMs a backup can't know, after a lost or compromised
  server** (#1461). §13.3 ends no VM: a spare may be a participant's VM, handed over by hand in
  a deployer's copy of the roster, which no backup holds. Step 5's spare teardown is gone. After
  main's key removal, step 5 now protects every VM of the workshop's scope, and lists every live
  VM with what the backup's roster says of it: `row <slug>` only where one row names the VM, its
  owner check passes and a match by address isn't a spare's; `UNPLACED: <why>` for every other.
  After a compromise it stops what may still have the old key: each running `UNPLACED` VM, by a
  stop that reads its instance again within the scope first, and each row whose key removal
  didn't end `ok`. After a lost server nothing is stopped. Step 7 removes the restored
  `spares.json` before the new bots start, so that they offer, start, adopt and end no spare
  from before, says which roster the new key is given with, keeps the new bots stopped after a
  compromise while a row's key removal ended other than `ok` or naming no live VM, and tells the
  organizers which tags nobody launches or retires until a deployer has decided their VMs by
  hand: no command decides that, and the guide says that it gives no steps for it (#1488).
  A lost server still running is stopped first; one deployer runs the section. ADMIN §3's
  `!start spares` row now says that the bot names each spare `fleet.read_spares` offers.
- **A first bootstrap cut after its switch** (#1462, its phase 1 and the fresh review of it).
  BOOTSTRAP §13.4's bullet for a `deploy.sh` killed outright still says to stop there, and now
  says what ends it: the next deploy of a later release from your machine, without
  `--bootstrap`, which builds that release at its own path and restarts every unit onto it (its
  check passes at once where no bot runs); or #1483's finish, where the release's own
  `deploy.sh` has one. It gives the reasons not to take `current` away and run §11 again, says
  what runs meanwhile and to seal `~/zab-admin/secrets` now, and gives a read-only check (every
  unit of zab active and enabled, and the IMDS rule loaded; Caddy is §12's) that tells a
  bootstrap that finished and lost only its last lines. The bullet also says that the temporary
  directory a killed `deploy.sh` leaves on your machine holds, at a bootstrap, a copy of the
  secrets. §11's *If it stops* is for
  a run that stopped on an error, with a new *If it was cut* for a cut or a kill; §13.1 and
  ADMIN §2.4 step 6 point there. Where an upgrade or a first bootstrap was cut before its
  record, the bullet says that record stays missing from the audit log (#1462 item 2). ADMIN
  §1.6 says where a process started before a deploy's switch takes its third-party packages
  from (#1462 item 19).
- **A failed restart in BOOTSTRAP §16 step 2, and `bot --check`'s lines in step 3** (#1462 items
  14 and 15, from #1458's Codex and review). Where step 2's restart job failed, the deployer
  reads the unit's state first: a bot active since before the line ran is the old one, its job
  canceled before its stop, so nothing is to be fixed and the checked restart runs at once,
  waiting only where its check refuses, for the time it names, while the old bot holds the
  line's grant; any other state is a restart to find the cause of, as before. In step 3,
  `GET /users/me failed (ConnectError)` or `(ConnectTimeout)` is a connection to Zulip never
  made, the request never sent: the bot's zuliprc is unverified, not cleared; wait, and check
  again. Every other line, another error's name in parentheses included, is handled as before.
- **ADMIN §2.4 step 6's words** (#1462 items 16 and 18). After a clean-up cut twice, the deploy
  again may be refused by the cut run's check still waiting, which names no time: run it again
  once that check has ended. *A pending plan stays pending* is a state of the restart of its
  own, no longer under *The hold ends*; the `deploy.sh` item's "Both ends need #1298" is an item
  of its own; and "`deploy.sh`'s check is the same `--hold`" points above, where it is.
- **BOOTSTRAP's reads of `deploys.jsonl` by hand take its readers' rule, on every line
  `deploy.sh` writes** (#1462 item 6): the rollback's (§13.4), §15 step 7's and §17's two
  commit reads, and the two lines a deployer reads by eye. Each first splits lines as the
  readers do, a carriage return ending one as a newline does, and keeps only lines that are one
  whole record. A commit read then takes the last record of the release, and its commit only
  where it is one. Before, a record an append cut short after its commit, or one an older
  `deploy.sh` joined to the next, could give the cut commit or another release's, where
  `deploy.sh` and the server skip that line; §15's and §17's form gave a cut line's whole text.
  A doc test runs the four commit reads as pasted against the server's reader. A line edited by
  hand can still read otherwise (a blank after its `}`, a `,}`), which the rollback's sentence
  says.
- **BOOTSTRAP §16 step 2, after a restart that failed** (#1462 items 21 and 22, from #1480's
  last reviews). The two states of the bot now part at the line's restart, its last command,
  not at its start: a bot that systemd started again after a crash during the line's check,
  then a restart job canceled before its stop, still runs and holds the line's grant, where
  the step said that systemd's stop had ended the hold. Both states now quote the check and
  the restart alone, as ADMIN §2.4 step 6 gives them, instead of pointing to §13.4's block,
  whose first lines are about an in-band upgrade. The first state no longer says the running
  bot is "on the old secret", which holds only of an admin bot's own key. In step 3, "Other
  names in parentheses" replaces "Any other name": a `ProxyError` comes before any request is
  sent.
- **ADMIN §3.3's stray guard holds in any locale and with `nocasematch` on** (#1463, items 7
  and 8, from Codex on #1451). Its sets are spelled out, as BOOTSTRAP §13.3's spares block has
  them: under a UTF-8 locale bash's `[0-9a-f]` and `[a-z0-9-]` take hundreds of other
  characters, such as `²` and `é`. The block turns `nocasematch` off first, which would let an
  upper-case `INST` pass for an instance ID, and the participant's own VM for the stray. The
  spares block's test quotes its stand-in's log path, which broke under a `--basetemp` with a
  blank.
- **`teardown.py`'s exit code is stated in one place** (#1463, item 3, and the review of #1470).
  The exit paragraph, the module doc's and `workshop/aws/README.md`'s alone, states what each
  code guarantees: 0 no refusal and no failure, and outside a dry run every VM selected ended but
  one kept as protected without `--strict`; 2 nothing changed; 3 no termination sent, at least
  one VM read and each still there; 1 anything else. A test lists the cases. `--help` gives the
  same in brief. The other sentences say that the run fails, with no number. The module doc says
  where a roster that doesn't read refuses the whole run (its first check, and after the
  question, with `--only` or for a spare, a protected VM read as a spare by then included),
  where it refuses one VM (before a try alone), and that a whole-scope run otherwise needs it
  only at its end.
- **A deploy cut after its switch** (#1464; BOOTSTRAP §13.4, ADMIN §2.4 step 6). After a cut by a
  TERM or a hang-up, run the lines the cut run printed. After a kill (SIGKILL), or a second signal
  during its clean-up, stop there and change nothing: nothing is exposed, and the next deploy from
  the deployer's machine ends it (where the release before is 0.2.27 or later, that release again,
  reused, and then this one end it once the cut run's hold has ended; this one is reused too where
  it is 0.2.27 or later, and otherwise comes after the read below). Never go back to a release
  before 0.2.27 while a unit may still run from it: its own `deploy.sh` rebuilds its tree in place,
  under them. The modes that would finish such a deploy, or remove a release `deploy.sh` won't build
  again, are #1483.
- **A downgrade to a release before 0.2.27** (BOOTSTRAP §13.4, *A release `deploy.sh` won't
  build again*) comes only after one read, just before its prompt's answer, which needs no
  root: the root helpers each `inactive` or `failed`, the long-running units started after
  `current` last moved, and no command started by hand through `current` before then.
- **The rollback of *After an applied upgrade*** first reads the commit the server's deploy record
  names for the earlier release. Where `~/zab`'s tag names that commit, it deploys from `~/zab`.
  Otherwise, where the server took that release in-band from the public repository, it deploys with
  `~/zab`'s own `deploy.sh` of that release and a bare clone of the public repository as `--repo`:
  `deploy.sh` checks the published tag as it checks every tag, and nothing of the clone is checked
  out or run.
- **The signature checks made by hand in BOOTSTRAP** (§6.5, and step 2 of *Onto the public
  repository's commits*) now take `git verify-tag`'s verdict and its `Good "git" signature for …`
  line, since the old form, `tag -v … 2>&1 | grep`, could be satisfied by a tag's own message.
- **The rollback of *After an applied upgrade*** (#1483, item 26; BOOTSTRAP §13.4) checks
  `~/zab`'s tag by hand, with §6.5's line, before either case makes `~/zab-<release>` and runs its
  `deploy.sh`, which runs on the deployer's machine before it checks anything; also where that
  worktree exists already, and again after the fetch of a tag `~/zab` lacks. Where it prints
  nothing, deploy nothing. The deploy line then runs only from a worktree at the tag's commit.
- **The in-band upgrade's setup** (BOOTSTRAP §13.4) and the adminserver README's deploy block
  check the running release's tag by hand before they make its worktree, whose `ssh-rule.sh`,
  `deploy.sh --review`, `render_policy.py` and `upgrade.py` then run.
- **Every check by hand of a release tag's signature** (BOOTSTRAP §6.5, §13.4's setup and
  rollback, step 2 of *Onto the public repository's commits*; the adminserver README;
  `tools/publish/README.md`) also holds the tag object's own name, read with `git for-each-ref
  --format='%(tag)'`, between `git verify-tag`'s verdict and the Good line. A ref renamed to
  another release's signed tag passed the signature alone.
- **The check before the export** (#1483, item 22; `tools/publish/README.md`, *Its place in the
  release*) takes the same form, with the tag's commit from `rev-parse`, in place of a grep of
  `tag -v`'s output, which a tag's own message could satisfy.
- **SECURITY.md's check of a release tag** (#1483, item 23) is `git tag -v`'s whole output, never
  its exit status or its `Good "git" signature for …` line alone: it exits 0 also for a tag
  signed with an OpenPGP key of the reader's own keyring, and a tag's message can hold that line.
- **After a lost or compromised server, and `!teardown spares`: the guides corrected** (#1488).
  The adminserver README's restore stops both units with `systemctl disable --now` and ends with
  `enable --now`, so that a reboot during it starts neither bot nor waker, as BOOTSTRAP §13.3's
  step 7 needs after a compromise. In §13.3's step 5, the stop of an `UNPLACED` VM refuses one
  whose `participant` tag is blank or that has a `zab-admin` tag, as the listing does; the stop
  of a row's VM says to add each other scope tag; `protect.py`'s line for a VM already protected
  is quoted; and the rows that step 7's wait is for are noted. ORGANIZERS and BOOTSTRAP §17 say
  wherever they give `!teardown spares` that a spare handed over by hand rules it out.
- **After a spare handed over by hand, no `!teardown spares`** (#1490; ORGANIZERS §4.1, "A VM
  is broken", and §7.2, "A broken VM"). A deployer who replaces a broken VM with a spare by
  hand changes their own copy of the roster and `spares.json`, not the server's, so the bot
  still lists that spare, and `!teardown spares` would end the participant's VM, which keeps the
  spare's tag. Until the deployer says the server's copy is current, the organizers end the
  other spares by name, such as `!teardown zab-spare-2`, and never name that one in `!adopt-spare`.
- **Codex 0.177.3, the pin since 0.2.26: its package searched for emSign ECC Root CA - G3, and its
  own roots probed** (#1530, #1532; DECISIONS, #1517's G3 row of 2026-12-12 and #1532's of
  2026-12-24). `workshop/admin/README.md`, `workshop/ami/README.md` and `ca_env.py`'s comment say
  so.
  - A byte search of the release package, checked against its pin's SHA-256, with nothing run, found
    none of G3's forms searched in its 44 files or in the streams inflated from them, with ISRG Root
    X1 found as the control; nor in the package's two zstd frames, both in `bin/codex`, which hold
    app-server schema exports.
  - #1328's 18 probes of Codex, run again on 0.177.3 on the test VM, end as on 0.169.1. With no CA
    variable set, as on the image, each API connection probed reached its host only through the
    system store; `SSL_CERT_FILE` or `CODEX_CA_CERTIFICATE` adds roots of Codex's own.
- `docs/testing/codex-workshop-settings.md` adds 0.177.3's settings as read on the test VM for
  #1517: the default model and effort, the model catalog, the `persistent` effort, accepted and
  tried on a short turn only, and the approvals' reviewer, which wasn't read (#1520). It says from
  the source that the image's `config.toml` lines serve 0.177.3, and where its `!effort list`
  sentence departs from the live check's comment (#1532).
- **No check of the e-mail visibility on the workshop's first morning** (#1538; ORGANIZERS
  §3.8, item 2). The organization's default for *Who can access user's email address* is set
  once (§1.1, BOOTSTRAP §5.2), and only an administrator changes it, so the item now says there
  is nothing to check; the items after it keep their numbers. ORGANIZERS §3.1 says that git's
  `user.email` on a participant's VM is their row's e-mail, as `user.name` is their Zulip name,
  and that the agents' commits carry their bots' instead (SPEC §5.5). The setup runbook drops
  the same check from its steps 0.2 and 14, which stay as stubs, and its step 4 says how to read
  a new row's line whose e-mail is Zulip's placeholder.
- **The fleet of the above-half phrase rule, defined whole** (#1559 item 3; ADMIN §2.5,
  ORGANIZERS §1.2). Both said *the fleet* is the rows with a VM. The bot counts the rows with a
  VM that no `!retire` ended, as ADMIN §3.3 and ORGANIZERS §5.1 already said, and both now say
  so. A row `!roster remove` excluded still counts while it has a VM, though `all` leaves it out.
- **The VMs kept from the 2026–27 workshops end on May 31, 2027** (#1238): ORGANIZERS §5 says how
  their organizers end them, with §5.7's schedule, and ADMIN §5.1 what must outlive that day, the
  backups included. A token that expires on May 31 at 00:00 UTC lapses too early: the end is at
  15:00 UTC.
- **ADMIN §11 plans for 500 participants at once in spring 2027, not 1,000** (#918), with a table
  of the limits there: which hold, which need a request and which a measurement.
- **Decided, and said where the guides left it open:** a VM launched before #917 keeps its Elastic
  IP until it ends (#917); the admin server doesn't update idle VMs by itself for now (#996); the
  files host sets no limit on what one repository can cost it (#1599). `docs/DECISIONS.md` has the
  entries of Dec 23, with #1488's and #1606's.
- **An `ssh` by hand to a VM, in the guides, trusts the host keys it names, and no others**
  (#1755). The blocks that log in to a VM with the workshop's `known_hosts` still read your own ssh
  configuration, or took a key from `/etc/ssh/ssh_known_hosts` too. They have the scripts' options
  now, `-F /dev/null` and `GlobalKnownHostsFile=/dev/null`; `docs/BOOTSTRAP.md` §3.6's
  `~/.ssh/config` entry for the server has the second as a line, to add to yours.
- **The guides say what this release's reviews found missing** (#1462, #1407, #1648, #1163 and
  others). `docs/BOOTSTRAP.md` §16 step 3 says what to do when `bot --check` names a key whose
  `GET /users/me` fails or that is another bot's: generate no new key, check again, and download
  the same bot's zuliprc once more. `workshop/admin/README.md` §6 has a table of what a refused
  uninstall has done by then. `docs/ADMIN.md` §1.8 describes the alert on a waker entry that is no
  longer its row's, §5.1 names the domain's registration among what expires, and §7 has scenario
  A34. `docs/ORGANIZERS.md` says where the plan and `!status` name what a VM runs with.
- **ORGANIZERS §5.3 has the last step for a stopped row that was never opted into the waker**
  (#1484). The rollout that puts it back in service stops again a VM that it started, and no message
  wakes that VM: `!start bob` comes last. §3.3 says to ask a participant with two Zulip accounts
  which of them they will use, before a deployer rebinds their row (#1587).
- **A login by hand to the files host leaves out your machine's `/etc/ssh/ssh_known_hosts`**
  (#1755): `workshop/files/README.md`'s commands have `-o GlobalKnownHostsFile=/dev/null` now, as
  the ones for a VM have.

**Tests and CI**

- The offline test of a signal during an `upgrade.py` command signals once the command's trap
  is set, and gives a trap the real `END_WAIT`: a slow runner had it killed mid-trap, which
  left the trap's file empty (#1185).
- Scenario 9 checks the live link against Zulip's own rendering of the answer
  (`POST /messages/render`), its first `<a href>` to the file server, where it modelled
  Zulip's markdown in regular expressions (#1223).
- The admin end-to-end suite's A18 reads the `!waker on` plan as push_waker.py prints it since
  #1088: zab-test-c's line, with its instance and two bots, and the second workshop's totals,
  and fails on any `name = …` line of the entry or any e-mail address. It still read the entry,
  and failed. An offline test reads this checkout's push_waker.py dry run as the plan shows it.
- CI runs the public export's checks on every pull request and every push to main (#1133), in a
  job of its own: `tools/publish/export.py --check`, a release's export less its suite and its
  release tag, which names each finding by its rule, file and line. A test literal shaped like
  an account ID had passed review and CI, and only the release's export caught it (#1235).
- The admin end-to-end suite's A10 approves its held plan only once the watcher that stops the
  plan's apply is looking (#1239). Started over SSH and sudo, the watcher could begin after a
  short apply had ended, and then waited out its 180 seconds. An offline test runs the watcher
  locally against an apply that ends before the watcher could have started.
- The archive check's test of what libarchive writes passes under `LC_ALL=C` (#1052), which the
  export's suite inherits from the maintainer's shell. In the C locale libarchive could not
  convert the test's UTF-8 member names: its pax writers crashed the interpreter (libarchive
  3.7.2), and its gnutar writer wrote a member with no name. The test now writes them under a
  UTF-8 `LC_CTYPE` and checks that each name was taken, and another test runs it under
  `LC_ALL=C`. The rest of the offline suite passed under `LC_ALL=C` as it was.
- The test of `app_server_instance` waits, up to five seconds, for its child's new name in
  `/proc/<pid>/stat`: `Popen` returns before the kernel renames an exec'd child, and a runner
  had read `(python)` (#1257).
- `zab dev record-claude` no longer crashes on a `system/permission_denied` event, whose
  `message` is the rejection's text, not an assistant message (#1065): it read every object's
  `message` as a dict to find the tool calls its steers wait for. SPEC §9.1 no longer gives
  haiku as a model that takes no effort: on Claude Code 2.1.311 it names `claude-haiku-5-5`,
  which takes one, and the backend goes by the model check's `per_turn_effort_active`.
- The admin end-to-end suite's A26 checks the 6 hours EBS allows between growths from EC2's
  start of the growth (the bots' next try and `!grow-disk`'s refusal), and that the console
  shows the grown size and, in a priced region, its cost estimate prices it (#998's criterion
  4, live). It skips before it starts a VM, and compares the bridge's marks only once each is
  known. A6, once its fill is removed, whatever else failed, asks `!status` until the read kept
  for the collector is below 85%, and fails when none is, since the automatic growth would then
  act on the fill. Its collector's stop can no longer leave the collector stopped (#1047).
- **A36, a kept VM named by its instance** (#917, provisional; ADMIN §7), in A18's module on
  `zab-test-c`: v0.2.25's `launch.py` gives it an Elastic IP and the server's row is named by it,
  as the kept fleets are; then `scan_hosts.py --rekey` (the pin copied under the instance, then
  `unchanged`), `!status` and a rollout with the pin at the address deleted, a stop and a start
  that keep the address, its release while the VM is stopped (by the rig's gate, which allows
  `disassociate_address` on a test workshop's Elastic IP alone), a start at AWS's address with
  `known_hosts` unchanged, and `launch.py` on the rekeyed row and on one named by the released
  address. Its harness (`harness/rekey.py`) is tested offline.
- The end-to-end rigs reach a VM the roster names by its instance (#917): the participant rig pins
  its key under the instance, passes push_config.py the rig's region and scope, checks that the
  roster's `instance` is the tagged test VM (and, for a build from before, that its `ip` is the
  VM's address too), and follows the VM to its new address after a stop and start (`Vm.at`,
  `cleanup.vm_up`, the cold-import part); A18's laptop passes `scan_hosts.py` and `join_server.py`
  the second workshop's region and scope. A rig row without an `instance` is run as before.
- `tests/waker/scale_rig.py` measures, offline and on fakes, what a fleet costs the admin server:
  the waker's memory, open files and starts after an outage of Zulip's or its own, many
  participants' wakes at once under AWS's documented limit on starts, and the collector's passes.
  500 participants are its default (#918).
- Automatic disk growth's tests kill the review of #1003's four surviving mutants: the month-end
  run waits for a growth, two growths of one workshop run side by side, a restart takes each
  record's own count of failures when a `cleared` record was lost, and a read made before the
  last try, still fresh, grows nothing (#1005).
- A new admin scenario, A37, runs the kept fleets' release path live: `!rollout <rc>
  every-workshop`, then with `if-idle` and one VM held busy, then `!trust-fix every-workshop`,
  each from the server's bot, approved once, with a result for each workshop, then the line for
  both and `plan_end` in the audit log (#1031 item 7; ADMIN §7). It runs in A18's module, the
  only place where the second test workshop has a VM, and in a run without A9, which ends the
  first workshop's VMs before A18: `--scenarios A2,A4-A7,A18,A37`. Its readers are tested
  offline against what the real runner posts and records for such a plan.
- The files host bootstrap's offline test pins step 7's own `enable --now` of the timer, right
  after its run and before the status is read, and the block's stop where that enable fails;
  and that after each of step 7's stops the clean-up still removes step 6's temporary
  Caddyfile and a `Caddyfile.new`, and starts the timer again (#1138). Each fails with the
  line it pins taken out, which no test caught before.
- A26 also checks the projection zab-test-b's console page shows against the snapshot it was
  rendered from, and bounds the growth's price from both sides: the projection less the
  launched size's is the volume's price from the growth, or from the month's start if the
  growth came before it, to the month's end, within $0.011 either way, where an overcharge
  passed (#1272).
- Each pull request adds its CHANGELOG entry as a fragment, `changelog.d/<issue or slug>.md`,
  whose first line names its section, and no longer edits `CHANGELOG.md`, where sibling pull
  requests conflicted as each one merged (#1274). The version PR runs `tools/changelog.py
  assemble X.Y.Z`, which writes the release's section from the fragments and the entries still
  under `## Unreleased`, in the sections' order, and deletes the fragments. CI runs
  `tools/changelog.py check` on every pull request: each fragment names a known section, and its
  entry is a bullet wrapped at 100 characters. `changelog.d/README.md` has the format.
- `tools/changelog.py check` reads a fence as CommonMark does for list items, indented at most
  three spaces past the text of the item it is in, but for the corner cases #1299 lists: a `~~~`
  line six spaces into an entry, after a blank line, is an indented code block's text, which it
  refused as a fence never closed. It refuses a line at column 0 that isn't `- ` and the text,
  or that is a thematic break, which would end the list of entries. A test holds the
  export's exemption of a docs update, whose branch takes its pull requests' fragments (#1285).
- `zab dev record-claude` stops the first turn of `background_resume` and `steer_resume` after its
  answer, as `!stop` would, since Claude Code 2.1.311 otherwise waits for the background command
  that the second turn is to report; and it prints the length of a result, never its text (#1291).
- `zab dev scrub` blanks what the account's hooks print, and scrubs a record whole where its text
  holds a raw U+2028, U+2029 or U+0085. It refuses a file, and says at which record, where an
  object's key holds what it redacts: it rewrites no key (#1291).
- The tests replay recordings of Claude Code 2.1.311, the version the VMs run, in place of
  2.1.283's: every scenario of `zab dev record-claude`, `claude --help`, and, new, a session's
  transcript with a sub-agent's notification (#1291, #1389). They read the recordings of one
  version, set in one place, and `docs/testing/claude-fixtures.md` says how to record them on the
  test VM at the pinned version and what to check before one is committed.
- `zab dev scrub` replaces what a recording says of its account's limits (how much is used, when
  they start again, credits, the plan) with fixed values, and keeps the shape. The committed Claude
  Code and Codex recordings are scrubbed so, and the public export refuses one that isn't (#1291).
- `zab dev record-claude` writes `steer_text`'s message 2 s after `system/init`, not after the
  prompt's echo, which Claude Code 2.1.311 may send only with the finished answer (#1291).
- `zab dev claude-turn --task-tools` runs a turn with the task tools, as
  `[backends.claude] task_tools = true` does for the bridge; without the flag an inherited
  `CLAUDE_CODE_ENABLE_TODO_TOOLS` is removed, as before (#1291).
- `tools/changelog.py check` reads a fragment's lists, fences, Setext headings and thematic breaks
  as markdown-it-py's CommonMark does, where it refused some valid fragments and accepted some
  whose fence CommonMark leaves open (#1299). A Setext heading's underline and a thematic break
  end a paragraph, so a `2.` after one starts a list; an item that starts blank has its text one
  column past its marker, whatever spaces follow, and holds nothing after a blank line; a line
  less indented than its paragraph's item starts a list item there, or, four columns into the
  item it reaches, is indented code where it would end the paragraph. The fuzz of #1292 now
  agrees with markdown-it-py on all of 180,000 random fragments, against 11 to 18 in 30,000; with
  `- - -`, `***`, `<div>` and `> ` added, it differs only where a fragment holds an HTML block or
  a block quote, which `check` doesn't read, and no fragment it accepts puts a line past its own
  entry in a code block once assembled. `check` also takes time linear in a fragment's size,
  where blank lines in a fence under many nested items took quadratic time.
- Each pull request that resolves a VERIFY item adds its row of `docs/DECISIONS.md`'s
  verification log as a fragment, `docs/verification.d/<issue or slug>.md`, and no longer at the
  end of the table, where sibling pull requests conflicted as each one merged (#1330). The
  version PR runs `tools/verification.py assemble`, which appends the rows at the table's end, by
  date, and deletes the fragments; until then, the newest rows are in `docs/verification.d/`. CI's
  `changelog` job runs `tools/verification.py check`: each line of a fragment is a row of the
  table, with its six cells as GitHub splits them, a date first, and none the table has already.
- `tools/changelog.py check` refuses a fragment that holds, on any line, code included, a link
  reference definition, whose label would turn the same text in every other entry into its link,
  or an HTML comment's start, or a closing tag of the page's body or of the page itself, after
  which GitHub shows no older release (#1331). It refuses an HTML block and a block quote too,
  which it doesn't read as CommonMark does: an HTML block before a Setext underline let a long
  line through. `changelog.d/README.md` lists what a fragment may not hold, and each refusal says
  what to write instead. Each fragment `check` accepts, assembled between two others, has the
  CommonMark tokens it has alone, and leaves theirs as they are alone, but for the paragraphs a
  blank line in an entry gives every entry of its section, as a loose list has. Raw HTML within a
  line, which `check` doesn't refuse, can still change the page GitHub renders.
- **A10 checks the restart's hold live on the rig at every release** (#1337; ADMIN §7). Its gate
  and plans part read the hold's lines and files, and new parts run BOOTSTRAP's own blocks as
  the document has them: a check interrupted by SIGINT, §13.4's in-band restart block while an
  apply is held (an approval meanwhile answered `busy: the bot restarts shortly …`, the apply's
  result before the restart, never `⏹`), a granted hold refusing that block and `deploy.sh`,
  and §16 step 2 with a decoy secret. A10b checks the hold's files and `bot --check` after its
  restart.
- The tests that reload this user's systemd manager, the sandbox probe among them, do it through
  `tests/workshop/usermanager.py`, under one lock in the user's runtime directory, so that two
  xdist workers never reload it at once (#1339). A failure says what `systemctl` printed, where
  it gave only its exit status, and a `daemon-reload` that fails is tried once more, its first
  failure kept in a warning.
- The admin rig's setup deletes the deploy keys that earlier runs' VMs were given on its test
  repositories, `MathAgents/zab-test-a`, `-b`, `-d` and `-r`, once it has terminated every VM of
  the test workshops in the rig's region: each key titled exactly `zab ws-<slug>`, and no other,
  with the rig's token alone (#1352). They grew by one a run, and A5's two reached 101 on Dec 7.
  A repository whose keys can't be read is named and left alone; one that GitHub names otherwise
  or shows public, and a deletion that GitHub refuses, stop the run.
- **`tools/changelog.py check` refuses raw HTML outside code, control characters, and holds
  `CHANGELOG.md` to the fragments' rules** (#1355). A fragment may no longer hold, outside
  inline code and fences, a `<` followed by a letter, `/`, `!` or `?`: GitHub drops a tag it
  doesn't know, and a table's tags, an unclosed `<div>` or a `</ul>` move the rest of the page
  into an entry or out of its list. Code spans are read over a paragraph's lines, links as
  GitHub reads them, and a bare URL takes a backtick after it in, as GitHub's autolink does;
  autolinks and `a < b` are fine. It refuses every control character but the tab, and DEL,
  which GitHub's renderer can read as a blank inside a tag. A closing body or html tag is now
  refused only when a blank, `/`, `>` or the line's end follows its name. `check` and
  `assemble` refuse a `CHANGELOG.md` that breaks these rules, naming the line. Four
  placeholders written as tags in `CHANGELOG.md`'s older entries, which GitHub showed as
  nothing (`<ws>`, `<the agent>`, `<time>` twice), are now in inline code.
- **A10's hold parts check more, and fail less on a slow rig** (#1356; ADMIN §7). After the
  interrupted check, an approval is answered as with no hold. A `systemctl kill` keeps a granted
  hold, and a refused deploy leaves no release directory. After a restart, an approval sent
  again must be taken: a plan that the rig's 2-minute TTL expired is requested again. A failure
  that may have restarted the bots waits for them to answer before the next part, and §16's part
  withdraws a request left on any way out. The expected `busy` texts are written in the harness
  from ADMIN and `planning.py`, and the check's lines are matched offline against the pieces of
  `inflight.py`. §16's part needs no VM, and runs with A10 selected alone.
- **`tools/verification.py` and the export read links and cells as GitHub does** (#1384, from
  #1368's review and Codex). An escaped backtick no longer opens a code span that hides a link;
  a link out of the checkout or into its `.git` is refused; in CI a refused link's target is not
  printed; a `|` right after a backslash is an escaped one, as cmark-gfm reads it. With `--base`,
  as CI's `changelog` job runs it, `check` refuses a row added to the verification log's table
  itself, but in a version PR, which adds a release to `CHANGELOG.md`. The export no longer
  reads a URL with a host, `//example.org/…`, or a scheme in capitals as a local path, and it
  now sees a `<…>` destination with a blank and a raw `<a href>`, from any Markdown file. Three
  rows of `docs/DECISIONS.md`'s log whose `|` in code made GitHub drop their last cells now
  write it `\|`.
- The fake Zulip refuses an empty or blank message as Zulip does (`BAD_REQUEST`, "Message must
  not be empty"), so that no test passes on a post Zulip would refuse (#1385).
- The EXIT-trap race of #1374 is forced in tests (#1388, from #1378's review): an `LD_PRELOAD`
  shim (`tests/workshop/slowfork.c`, built per run with the system's C compiler) makes a
  `fork()` in bash return only once the child exits or a signal arrives, so a child that
  signals the shell lands in the race on every run. With it, the files host's block cut at
  Caddy's restart, `deploy.sh`'s two clean-ups, and the image's scratch project each have a
  test that fails on the trap before #1378 (or before #1388, for the image) and passes now.
  Without a compiler, or with a bash the race doesn't reach, they are skipped, and the
  unforced tests of each trap's shape and clean-up still run. `test_deploy_sh_traps.py` is
  marked `deploy_rig`, as `deploy.sh`'s tests are.
- End-to-end scenario 17 no longer fails a run for the model's pace, nor for a block of Claude's
  own text (#1389). Part 1 takes for the sub-agent's notification only the one Claude Code
  writes, naming the sub-agent's call or none, never a `<task-notification>` block in Claude's
  own reply, which on Dec 7 made the steer look answered after the end; and it fails without
  that notification, or with the answer later than it, which alone show the sub-agent still ran
  when the steer was answered. Part 7 reports each topic's gaps between Claude's notes and its
  checks with no note between them, and marks with ⚠️ a gap over 65 s or such a silent check,
  which never fail the part on their own. It fails a topic only where Claude's instructions were
  plainly not in effect while it waited: no note, no check, or more than half of its checks
  silent. Before, the 65 s bound failed the scenario unless the run was a release candidate's,
  and the runs of Dec 7 and 9 failed on one silent check in six or seven. `run.py` no longer sets
  `ZAB_E2E_RC`, which only part 7 read; `--require rc` still requires every scenario to pass.
- A36, the kept VM named by its instance, leaves less to chance (#1411): its first scan is tried
  again for up to 5 minutes while sshd doesn't answer, and a wrong key still fails at once; the
  Elastic IP is released only while EC2 shows the allocation its first part found on that part's
  instance; `scan_hosts.py --rekey` runs beside an `ssh-keyscan` that records its calls, so that
  "nothing scanned" is checked, not read from the output; and its last two parts run the
  `launch.py` of the commit under test, not the working tree's.
- Scenario 11's own clean-up, too, no longer runs `push_config.py --idle-stop 0` where the tested
  build would connect to an address the test VM has lost (#1411): the run stops there. It and the
  run's clean-up now say what takes idle stop off.
- The admin rig's gate refuses more (#1411): `TagSpecifications` on a call other than the rig's
  three creating ones, or without the created resource's own `zab-role=test`; a
  `disassociate_address` of an address with no association; a `release_address` with any parameter
  beside the allocation ID. The participant rig's clean-up no longer runs `push_config.py
  --idle-stop 0` at the roster's old address when the build or the row reaches the VM by its `ip`
  and the VM has another one since scenario 11's start: the report says why.
- The export's check for links to dropped files (`tools/publish/export.py`, CI's `export scan`)
  no longer reads Markdown, HTML or URLs as GitHub does (#1415). It finds text shaped like a
  link's destination, an inline link's, a reference definition's or an autolink's, or like the
  value of an `href`, `src`, `srcset`, `longdesc` or `cite`, in code, comments and prose alike.
  It refuses that text if, with its entities and `%XX` decoded and its escapes taken off and
  again left in, it holds the name of a dropped file or directory as a whole name, such as
  `AGENTS.md` or `runbooks`, even with control characters between its characters. Nothing in
  it is split, cut off at an anchor, skipped for a scheme or resolved, so a URL or an anchor
  that holds such a name is refused too, with no way round it: write the link as prose. The
  refusal names the name, and `tools/publish/README.md` lists the names. The check reads each
  file in linear time.
- `tools/verification.py check --base`, CI's guard on the verification log's table, no longer
  takes a row moved, or two rows swapped, for a row added (#1415): a row inserted as it was
  deleted elsewhere is moved. A row amended in place with its old text added at the end is
  still added. An HTML comment, a block tag such as `<details>`, or a whole tag alone on its
  line right after the table ends the table, as on GitHub, where it was read as a row; a line
  that starts with a tag but no HTML block, such as `<b>x</b> | y`, is a row still. Each shape
  was checked with GitHub's renderer.
- `tools/changelog.py check` refuses a bare URL that holds a backtick, a bracket or a backslash,
  outside code, in a fragment or in `CHANGELOG.md` (#1420). GitHub reads those characters into a
  URL it links, and as markdown in one it doesn't, so two bare URLs on a line, one linked and one
  not, could hide a raw tag from the check, which read a paragraph's URLs all linked, then all
  not. With them refused, a URL reads the same either way, and the check reads a paragraph once.
  The refusal asks for the URL in inline code, or a blank before the backtick, the bracket or the
  backslash.
- **A10's hold parts take an approval refused as expired only once its plan's expiry has come**
  (#1422, from #1399's Codex; ADMIN §7), the expiry the store keeps, to the second, against the
  refusal's own time: a restart that expired every pending plan early passed before.
- CI runs a pull request's tests in two parts per Python version, `test (3.x, workshop)` and
  `test (3.x, others)`, in place of one `test (3.x)` job, whose step had reached 17.8 of its 20
  minutes; and the deploy rig's tests in two, `rigs (3.12, deploy)` and `rigs (3.12, others)`, in
  place of one `rigs (3.12)`. A push to `main` runs the same two parts per version and the deploy
  rig's tests as a third, `test (3.x, rigs)`. No test leaves a version it ran on (#1426).
- Reads of the test VM or the admin server that failed no longer pass an end-to-end check as 0 or
  as nothing found (#1430). In scenario 8, a `du` that failed read as 0 MB, so "the worktrees grew
  by less than 50 MB" held, and a warm-up unit that couldn't be asked about read as not installed;
  in scenario 12, a side question's files, transcripts and rollouts that couldn't be listed read
  as none; in scenario 18, so did the jobs left running. In the admin suite, a waker's config
  (A20) or a roster (A22) that couldn't be read was an empty one, and any failure to ask the
  instance metadata service as another user was its refusal (A13). Each is now an error, and an
  SSH failure of `du`'s is the rig's. Scenario 17's script takes the VM's clock from `python3`,
  not from GNU `date`, so that its offline test runs on a Mac too.
- The admin end-to-end harness's reset of the test workshops, which every session's setup runs with
  the bot stopped, also sets the audit log and the starter's start log aside on the rig's server,
  in `/var/lib/zab-admin/e2e-records-` and the time (the newest 10 are kept). So a session on the
  kept server starts with no setting on record, as on a new one, and the suite's result no longer
  depends on what earlier sessions left (#1430, #1559). The run's *Start-up* names the copy, and
  A12 checks the chain heads posted since then.
- The admin end-to-end harness, from its reviews' notes (#1430, #1559). A note no longer shows
  the end of a version such as `ubuntu0.24.04.1` as an address. The guard before a VM's start
  leaves out the very instances that the start reuses, not every VM of the same names, and A9
  asks it before it starts `zab-test-b` for its spare. A run started while a test VM is still
  stopping waits for it, at most 5 minutes, where it was refused. A dry run's teardown plan
  stops the server that its own plan leaves. A `--fresh-server` run cut while EC2 answers the
  lift of the termination protection says so in its last line. A2's count of hidden addresses
  never shows a code of Zulip's it doesn't know, and A16 shows a refused `channel=` plan whole.
- The end-to-end harness, what its reviews left (#1430, #1413, #1542). The `summary.md` of either
  suite, which goes on a pull request, shows no IPv4 address, EC2 instance ID or AWS account ID;
  `report.json` and what the run prints have them. An interrupt during the clean-up of A30, A34
  or A37 still stops the VMs. A10b reads every page of its repository's deploy keys, and
  its calls and the prune's go to github.com, whatever host `gh` is signed in to. A24 reads the
  cell that names `DISABLE_UPDATES` too. A28's skip says what to select instead. A16 fails with
  the whole of a refused plan. Scenario 8 takes its Lean project from the commit that a new
  topic starts from, and a seed that fails before its commit removes what it made.
- Admin scenario A22 runs `!roster remove` and `!roster restore` of two rows, one plan each
  (#1433, for #1428): after its second sync, it appends a second row, `zab-test-sync2`, never
  provisioned, with no Zulip ID and an `example.invalid` address, as zab-admin, so that no new
  Zulip user is needed. The sync between them lists both rows excluded, and the last sync
  removes both. Its report's notes hold the two plans' lines. Offline, the real `roster_sync.py`
  takes the appended row as A22 does: it removes and restores it with another row, one run each,
  and a sync then removes it, the other row's person still in the channel. Three tests pin what
  the review of #1429 found unpinned:
  `--restore` clears a mark whatever the row holds, a hand-built list goes in roster order, and
  `!help retire` has no SEL line.
- The admin end-to-end harness's polls of the restart's hold (`hold.answered`, `withdrawn`,
  `kept`, `unmarked`, `said`, `restarted` and `granted`) give each SSH read only what is left
  of the poll's time as its own timeout, so one slow read no longer carries a poll up to a
  minute or two past it, and a read cut there is the poll's `TimeoutError` (#1462 item 13, from
  #1457's Codex). `expires_of`'s docstring says the minute a plan's header names is a lower
  bound on the expiry the store keeps, not the minute it ends in.
- The admin end-to-end setup bootstraps, deleting the rig's key pairs first, only a server the
  run itself launched. On a server it found, it reads `current` as `deploy.sh` does and
  upgrades, or stops, with the rig's key pairs kept and nothing deployed, when `current` names
  no release or the read fails: a failed read was taken for a new server, and a server whose
  first deploy was cut was bootstrapped over (#1468). `run.py --fresh-server` replaces the rig's
  server, terminated and gone before the new one is launched, so that a run can bootstrap on
  purpose; the report names the server replaced (ADMIN §7).
- End-to-end scenario 17's check that `!stop` aborts a Codex sub-agent's turn can fail (#1524). It
  took any `turn_aborted` in the sub-agent's rollout for the stop's, and every such rollout begins
  with a copy of one from the spawn, so it passed whatever the `!stop` did; its time was that of the
  harness's own reads over SSH, which failed a run on Dec 12 whose aborts had taken 0.07 s. It now
  wants an abort that the rollout didn't hold just before the `!stop`, stamped after it, and times
  it by that stamp: 30 s at most, as before, or 60 s after a bridge restart, as the answer has
  there. Reads too slow to tell are the rig's failure, not the abort's. The part after a bridge
  restart no longer takes the log line of an earlier `!stop` for its own.
- **Two more parts of the admin end-to-end scenarios** (#1560; ADMIN §7). A1 sends `!status all`
  glued to the bot's mention, and reads `❌ put a space between the mention and the command` and
  nothing else. A16 asks for its `!new-workshop` with `channel=` naming a channel nobody has,
  reads in the dry run that the apply would make it, and rejects that plan.
- `tools/changelog.py check` refuses a tag after a backtick string that GitHub may open no code
  span at, in code or not, in a fragment or in `CHANGELOG.md` (#1574). GitHub opens no span at a
  string of more than 80 backticks, and after a string that nothing as long closes, it may open
  none at a later string though one as long follows it, so that a tag the check read as code could
  show as raw HTML. The refusal names the string and the tag's line, and asks for the string
  closed or its backticks escaped, or, for a string of more than 80, one of 80 or fewer. A tag
  outside code is refused as raw HTML, as before.
- `tools/changelog.py` and `changelog.d/README.md` say what `check` is for, and no longer promise
  more than it gives (#1578): it catches raw HTML written by accident, as a placeholder like
  `<ws>` left outside code, which GitHub drops, and is no proof against an entry crafted to pass
  it, since it reads Markdown by hand where GitHub reads it with cmark-gfm. The README names
  three table shapes known to pass with a tag that GitHub shows raw, and says that in a table the
  refusal after a backtick string that nothing as long closes holds in its cell. What `check`
  accepts and refuses is unchanged.
- `tools/verification.py check --base`, CI's guard on the verification log's table, passes a
  change that leaves the table only rows it had, as often or less, however they moved: two swaps
  side by side, rows A, B, C, D to B, A, D, C, were refused (#1585). A row is compared without
  the blanks at its line's ends, which GitHub doesn't show, so that a row moved with a space
  added after it is moved still. A refusal names a row the table has more often than before:
  among rows moved, the new one, where it was a moved one. A swap beside a row amended in place,
  A, B, C to B, A, C', is refused still, and the refusal then says that the row it names may be
  one amended beside rows moved.
- The export's check for links to dropped files (`tools/publish/export.py`, CI's `export scan`)
  reads what GitHub links bare in prose too: `http://…`, `https://…`, `www.…` and mail addresses
  (#1586). A dropped name that ends one is found before the sentence's `.`, which GitHub leaves
  out of the link. A `%XX` is no longer joined to the next across a control character that a
  reference such as `&#1;` makes, since GitHub ends a raw HTML link at many of them.
  `tools/publish/README.md` names the two kept files that can't be linked to, and a test holds
  its list of names to the code.
- The checks by hand of `!model` and `!effort` on a test VM are written down,
  `docs/testing/model-and-effort.md` (#1588). They configure defaults that differ from the agents'
  own, so that the answers don't depend on what an agent's own default is that day.
- Through Jan 3, 2027 (UTC), one run of the participant end-to-end suite and one of the admin rig
  may go at the same time, five test instances at most: the admin side's three, and the test VM
  with the test waker or the test files host beside it. From Jan 4 one rig runs at a time again,
  with no edit (#1711). The test files host is on the admin side when the admin run names it, else
  on the participants', and one run at a time may use it. A participant run is now refused, on any
  date, beside a test instance that none of the known tags names, even a single one, and through
  Jan 3 beside another participant test VM. It is refused too, on any date, when its configuration
  selects an instance that is no participant test VM, one of the admin rig's say.
- The export's check (`tools/publish/export.py --check`, CI's `export scan`) can no longer fail
  with `FileNotFoundError` after a clean scan (#1769). The commit in its test copy started git's
  automatic maintenance, which runs detached from git 2.47 on, and could remove its lock file
  while the check removed the copy. The copy's git commands turn it off.

## 0.2.26

What is new since 0.2.25: Codex 0.177.3 on the participants' VMs, and `gpt-6.3-astra` as the
workshops' default Codex model, at effort `high` (#1517, PR #1519). The release is 0.2.25 with
the agents' pins moved (`src/zab/pins.py`): the bridge, the admin server's code and the files
host's are 0.2.25's. A Codex at 0.169.1, the pin of 0.2.22 to 0.2.25, doesn't offer
`gpt-6.3-astra`: there `!model gpt-6.3-astra` is refused as an unknown model, so the rollout is
what brings it. Each change cites its issue and then its pull request.

**Upgrade notes.**

- **The upgrade from 0.2.25 is in-band** (ADMIN §1.6, BOOTSTRAP §13.4, *Each release*), as
  0.2.25's was: review the published tag with 0.2.25's own `deploy.sh --review <commit> --since
  v0.2.25`, then send `!upgrade-server v0.2.26 sha256=<the review's SHA-256>` to the global
  admin bot. (The maintainer publishes the release with 0.2.25's `upgrade.py --publish`, #991.)
  Two privileged files change, the version in `pyproject.toml` and in `uv.lock`, zab's own
  entry. The deploy changes no IAM policy (`render_policy.py` is unchanged), no unit, no
  `admin.toml` key and no release path. The pins aren't a release path: a rollout reads them
  from the wheel of the release it installs. 0.2.25's plan helper writes this upgrade's plan, so
  its `render_policy.py:` and `files host:` lines come right after the SHA-256's.
- **The files host needs no update:** its code (`workshop/adminserver/files-host-paths`) is
  0.2.24's, and `!version` reads it as up to date once the server runs this release.
- **A rollout brings each VM's Codex to 0.177.3** (SPEC §8.3), from 0.169.1; Claude Code stays
  2.1.311. The rollout's `zab service install` then restarts the VM's Codex daemon onto it, with
  or without `restart-codex`, and a Codex turn running then ends: roll out at a quiet time, once
  the plan's status table shows no running turn. Each such row notes `agent CLIs: codex 0.169.1
  → 0.177.3, claude current`. A failed download or check fails that row and leaves its Codex as
  it was. 0.169.1 stays on the VM beside 0.177.3. On a VM from 0.2.23, 0.2.24 or 0.2.25, the
  version, Codex and the default Codex model are all that change: the bridge's code, the agents'
  instructions and the settings are 0.2.23's. From 0.2.22 the rollout also brings 0.2.23's
  changes (the bridge, the agents' instructions, and the defaults `unmentioned = "last"` and
  Claude's effort `medium`), which the plan lists as changes for those rows. As at any rollout,
  each row keeps its settings (#1147), and a VM whose waker is on and whose idle-stop timer is
  off gets idle stop at 60 minutes, unless it was turned off on purpose (#704).
- **New topics start on `gpt-6.3-astra`; existing ones keep their model** (SPEC §5.3, §7.2 step
  2). After the rollout, a new Codex session takes `gpt-6.3-astra` at effort `high`, the VM
  config's, which `push_config.py` writes, and not the model's own default in Codex's catalog
  (`low` in 0.177.3's bundled one). A session that already exists keeps the model and effort it
  had: `!model gpt-6.3-astra` in its topic switches it, and `!model gpt-6.2-astra` switches it
  back, each keeping an effort both models take, such as `high`. A VM whose Codex is still
  0.169.1, after a failed step, starts new Codex sessions on Codex's own default model when its
  model list loads (it has 2 seconds); where it doesn't, the session keeps `gpt-6.3-astra`, which
  that Codex can't run: `!model gpt-6.2-astra` in its topic puts it on a model 0.169.1 has
  (SPEC §7.9). `!model ""`, Codex's own default, takes effect only once the model list loads.
- **A new effort, `persistent`, untested with zab.** Codex 0.177.3's bundled catalog lists for
  `gpt-6.3-astra` the efforts `low` to `ultra`, and `persistent` ("Keep working on long-running
  tasks"). `!effort` takes any effort that Codex's catalog lists for the session's model, so a
  participant can choose `!effort persistent` on `gpt-6.3-astra`. On the test VM a short turn on
  it ended by itself (#1517); how a long one behaves with zab's handling of long turns hasn't been
  tested. `!stop` ends a turn, as on any effort, and `!effort high` goes back to the effort new
  sessions start at. A later `!model` to a model without that effort resets it to the new model's
  default, and says so.
- **Who reviews an approval request, for a session that asks for approvals** (#1520; SPEC §7.6).
  This concerns a Codex session whose approval policy is `on-request` or `untrusted`, from a
  deployment's config, a project's defaults or `!new --approval`. The workshops' VMs
  (`push_config.py`), `zab init` and a session with no setting of its own take `never` (SPEC
  §5.3): on a workshop's VM, only a participant who opens such a session with `!new --approval`
  meets it, and approves in their own topic. Codex 0.177.3's schema documents the approvals
  reviewer, `approvalsReviewer`, with "Eligible OpenAI sessions default to `auto_review`", where
  0.169.1's said "Defaults to `user`"; `auto_review` is a subagent that approves or denies the
  request. zab's Codex backend sends `approvalPolicy` on `thread/start`, `thread/fork` and
  `turn/start`, and doesn't yet send the reviewer or read the one Codex reports. By Codex's source
  at `rust-v0.177.3`, a reviewer left unset is still `user`, and becomes `auto_review` only where
  managed requirements require it, as at 0.169.1; the source doesn't rule out another path. On
  the test VM at 0.177.3, a session opened with `!new --approval untrusted` posted its approval
  request in Zulip and waited, and after `!deny` the command didn't run; the reviewer Codex
  reported wasn't read, since zab doesn't show it (#1520). #1520 is to make zab send
  `approvalsReviewer: "user"` with every approval policy but `never`, and refuse a session whose
  reported reviewer is another. Until then, a deployment whose sessions use approvals may stay on
  0.2.25.
- **A rollout of 0.2.25 goes back:** it brings Codex to 0.169.1 again and names `gpt-6.2-astra`
  for new sessions. A session started on `gpt-6.3-astra` keeps it, which 0.169.1 doesn't offer:
  `!model gpt-6.2-astra` in its topic.
- **On your own machines,** `zab doctor` warns where Codex isn't 0.177.3, a warning and not a
  failure. **A new image** gets 0.177.3, `build_ami.py`'s default now (no image is built for
  this release: a VM from an older image gets it at its next rollout).

**Changes since 0.2.25**

**The agents' CLIs and models**

- **Codex 0.177.3, and `gpt-6.3-astra` as the default Codex model** (#1517, PR #1519; SPEC §5.3,
  §8.3). `src/zab/pins.py` pins the release package `codex-package-x86_64-unknown-linux-musl.tar.gz`
  of `rust-v0.177.3`, its SHA-256 `385ad23b…b850` computed from the download and equal to
  GitHub's digest, and `CODEX_MODEL = "gpt-6.3-astra"`; Claude Code 2.1.311 and
  `claude-fable-5-2` stay. `workshop/ami/build.sh`'s defaults and DECISIONS' pins table follow.
  Between 0.169.1 and 0.177.3, by a comparison of Codex's source at both tags (#1517), no
  method, notification or field that zab's Codex backend sends, handles or reads was removed or
  retyped, and no request it sends gained a required field.

**Docs**

- SPEC and ADMIN describe v0.2.26. SPEC §5.3 and `workshop/admin/README.md` §2 name
  `gpt-6.3-astra` as the release's default Codex model.

**Tests and CI**

- **The contract tests take Codex 0.177.3's schema** (#1517, PR #1519; SPEC §8.3, §15.2):
  `docs/protocol/codex-0.177.3/`, Codex's own committed schema at `rust-v0.177.3`
  (`codex-rs/app-server-protocol/schema/json`), which at `rust-v0.169.1` is byte for byte the
  schema generated on the test VM for 0.169.1. The recorded fixtures and the scripted
  app-server's wire validate against it.

## 0.2.25

What is new since 0.2.24: `!upgrade-server`'s plan says `render_policy.py: unchanged` only when
git finds no change to the file between the two releases, and its `render_policy.py:` and
`files host:` lines come before the list of privileged files, within the helper's first 40
lines, where a long list pushed them out before (#1173, PR #1175). Zulip's size limit can still
cut the plan's dry run shorter: where either line isn't in the message, read it in the whole
plan, which is attached. A deployer approves on that line, with no command of their
own (BOOTSTRAP §13.4). The bridge, the files host's code and everything else the server
installs are 0.2.24's. Each change cites its issue and then its pull request.

**Upgrade notes.**

- **The upgrade from 0.2.24 is in-band** (ADMIN §1.6, BOOTSTRAP §13.4, *Each release*), as
  0.2.24's was: review the published tag with 0.2.24's own `deploy.sh --review <commit> --since
  v0.2.24`, then send `!upgrade-server v0.2.25 sha256=<the review's SHA-256>` to the global
  admin bot. (The maintainer publishes the release with 0.2.24's `upgrade.py --publish`, #991,
  which needs the private repository it exports from.) Three privileged files change:
  `src/zab/admin/upgradehelper.py` (below), and the version in `pyproject.toml` and in
  `uv.lock`, zab's own entry. The deploy changes no IAM policy (`render_policy.py` is
  unchanged), no unit, no `admin.toml` key and no release path. 0.2.24's plan helper makes this
  upgrade's plan, so its lines keep 0.2.24's order; the new order and comparison show from the
  upgrade after this one.
- **The files host needs no update:** its code (`workshop/adminserver/files-host-paths`) is
  0.2.24's, and `!version` reads it as up to date once the server runs this release.
- **The participants' VMs:** the bridge and the agent CLIs' pins are 0.2.24's, which are
  0.2.23's, so a rollout of 0.2.25 changes the bridge's version alone, from 0.2.23 or 0.2.24,
  and needs no `restart-codex`. It keeps each row's settings, as 0.2.24's does (#1147). As at
  any rollout, a VM whose waker is on and whose idle-stop timer is off gets idle stop at 60
  minutes, unless it was turned off on purpose, by `!idle-stop 0` or a rollout's `idle-stop=0`,
  and a VM whose Mathlib isn't shared yet gets the shared one (#704).

**Changes since 0.2.24**

**The admin server**

- **`!upgrade-server`'s `render_policy.py:` line, from git's own comparison** (#1173, PR #1175;
  ADMIN §1.6, the plan's step 6). The plan helper compared the file's blob IDs at the two
  commits, and read a lookup that failed as a missing file: when both failed, the line said
  `unchanged` whatever the file did, and a change of mode alone read as `unchanged` too. It is
  now `git diff-tree` of the two commits at that path, which counts content, mode and presence,
  and a git that fails refuses the plan. The line and the files host's come right after the
  SHA-256's, before `privileged files changed: <n>`. Before, they came after that list, so
  more than 33 privileged files changed pushed the policy line past the 40 lines the bot shows
  inline, and more than 32 the files host's.

**Docs**

- SPEC and ADMIN describe v0.2.25.
- BOOTSTRAP §13.4, *Each release*: step 3 tells whether `render_policy.py` changed with no
  command of its own, from step 1's review, whose `P` lines list it when it changed; the IAM
  step that follows a change keeps its commands. Step 4 approves as the plan's
  `render_policy.py:` line allows (#1173, PR #1175).

**Tests and CI**

- The admin end-to-end scenarios A16 and A29 wait for the bots after a restart: A16's cleanup
  waits for its own restart, and A29 for any before its first command (#1169, PR #1170).
- The offline test of a mid-run `!effort` that reopens a topic waits for the struck notice,
  which the bridge posts after the reply (#1172, PR #1174).

## 0.2.24

What is new since 0.2.23: the files host is updated from Zulip (#993). `!upgrade-files vX.Y.Z`,
on the global admin bot, has the files host install the release the admin server runs. The
host's own update helper reads the request, verifies the signed release against the host's own
`allowed_signers`, stages and tests it beside the running service, switches, checks again, and
rolls back by itself. After a one-time bootstrap, which installs the release itself on a host
that has no helper yet (#1139), in a systemd unit of its own under the helper's limits, which a
lost SSH session doesn't end (#1148), nothing reaches the host over SSH. `!version` says what
the files host runs, and `!upgrade-server`'s plan says whether a release changes its code. The
host's address goes into `admin.toml` from Zulip too, with `!set-server` (#1142). Live
share links (#1109), whose files-host half 0.2.23 carried without deploying it, are served once
the files host runs this release (upgrade notes). The bridge is 0.2.23's, unchanged. Of a
row's `steer`, `multi-party`, `raw-log`, `unmentioned` and `claude-effort`, a rollout that
doesn't name one keeps the value the row's record still marks as named (a row with no record
takes the workshop's, from its rollouts of `all`), and gives the others the release's default;
its plan says first whether any of the five would change, from the record (#1147). Each change
cites its issue and then its pull request.

**Upgrade notes.**

- **The upgrade from 0.2.23 is in-band, and published in one command** (#991; ADMIN §1.6,
  BOOTSTRAP §13.4), as 0.2.23's was: 0.2.23's own `workshop/adminserver/upgrade.py v0.2.24
  --commit <commit> --review-sha256 <the review's SHA-256> --publish`, from its checkout, then
  `!upgrade-server v0.2.24 sha256=<the review's SHA-256>` to the global admin bot. The
  privileged files to read at signing are many this time: the files host's update helper and
  its units, all new under `workshop/adminserver/files-host/`, and `src/zab/admin/tagcheck.py`,
  which joins the privileged list, beside the changes to `deploy.sh`, the Caddyfile,
  `tmpfiles.conf` and the bot's unit. The deploy changes no IAM policy: `render_policy.py` is
  unchanged. It installs two more release paths, `workshop/admin/upgrade_files.py` and
  `workshop/admin/set_server.py`, whose root half is a new case of the privileged
  `src/zab/admin/confighelper.py` (#1142); a new
  directory, `/var/lib/zab-files-request` (zab-admin's, 0755, from `tmpfiles.conf`), which the
  bot's unit may write; and a Caddyfile that serves the one file there at
  `/_zab/files-host/request.json` (ADMIN §1.3, §4.3). 0.2.23's plan helper makes this
  upgrade's plan, so the plan's new line, `files host: its code changes since <running>`,
  first shows at the upgrade after this one.
- **`files_host_url`, a new key of `admin.toml`, is optional** (#993, PR #1126; ADMIN §1.6,
  §2.1; BOOTSTRAP §7.2): the files host's address, `https://<host>`. The upgrade doesn't need
  it. A server without it runs as before, with two things off: `!upgrade-files` is refused,
  saying that `admin.toml` has no `files_host_url`, and `!version` has no files-host line. To
  turn them on, set the key from Zulip after the server's upgrade, since 0.2.23's loader
  refuses it as unknown, and once the files host's bootstrap is done (next note):
  `!set-server files_host_url=https://<host>` to the global admin bot, approved by one
  deployer (#1142; ADMIN §2.11). No SSH session is needed. The server also needs
  `console_url`, since its Caddy serves the request. `!set-server files_host_url=none` removes
  the key, which a downgrade to an earlier release needs first.
- **The files host moves to in-band updates once, in one SSH session, with no update by hand**
  (#993, #1139; `workshop/files/README.md`, *The in-band update's bootstrap (once)*). A host
  that runs zab 0.2.18 or later and has no update helper, as one last updated by hand, gets this
  release from the bootstrap's block itself: from its signed public tag, verified twice, and
  installed by the release's own helper, with an in-band update's staged checks, switch and
  rollback. With port 22 open to the deployer's address alone, and a private scratch repository
  of the organization kept for this alone, never a participant's (the host gets a deploy key
  that writes to all of it):
  1. a fresh login as `ubuntu` with the dedicated key, and the block, pasted with its values,
     `RELEASE` being the release the admin server runs. It checks them and the tag, makes the
     selftest's user and key, writes `update.toml` and `allowed_signers`, and ends with that
     key: add it to the scratch repository's deploy keys, with write access;
  2. the block, pasted again. It installs the release, about 7 minutes on a small host, the
     service restarting once at the switch; then it installs the helper's units and the
     Caddyfile that serves the helper's status (Caddy restarts once), and leaves the dedicated
     key alone in `authorized_keys`;
  3. a new login with that key alone, from another terminal, then port 22 closed, for good.

  The block takes SECURITY.md's line as `ALLOWED`, and stops at another: as written it serves a
  host that takes the public repository's releases, not a deployment that signs its own
  (BOOTSTRAP §9). A host that runs a release before 0.2.18 is updated by hand first (*Updating
  a running server*, which stays as the route by hand, for break-glass). An update by hand
  records no `files_tree`, so a server with `files_host_url` says `· unknown` for that host in
  `!version` until its next in-band update. From the bootstrap on, the host's own status,
  `https://<host>/_zab/update/status.json`, says what it runs, and `!upgrade-files vX.Y.Z`
  updates it, after an `!upgrade-server` whose plan says that its code changes, on a server
  that has `files_host_url` (above).
- **Live share links are served once the files host runs this release** (#1109, PR #1110).
  Until its update, `zab share --live` fails as under 0.2.23, saying the files host may not
  serve live links yet. After it, 0.2.23's bridges make live links too: the VMs need no rollout
  for them.
- **The participants' VMs:** the bridge and the agent CLIs' pins are 0.2.23's, so a rollout of
  0.2.24 changes the version alone, and needs no `restart-codex`.
- **The rollout keeps each row's settings, and its plan says so** (#1147, PRs #1153 and #1157):
  the first plan of each workshop's `!rollout v0.2.24 all` reads the records of every earlier
  rollout, and its first note says whether any of the five settings would change on a row:
  `**Settings** (kept since 0.2.24, #1147): no change on any row from the record.` where
  nothing does. A line under it names each change, a row with no readable rollout on record,
  a value not confirmed on its
  VM, and, once, a value an organizer named that came back to its default after an earlier
  rollout. No search of
  past rollouts' commands is needed before it.

**Changes since 0.2.23**

**The files host**

- **Updated from Zulip, by its own helper** (#993; ADMIN §1.6; `workshop/adminserver/files-host/`,
  privileged). Root runs `update.py` from the running release, with the system `python3 -I -B
  -S` and the standard library alone, each minute, from a timer. As root it runs no file of
  `workshop/files`, no apt, and nothing of Caddy's: the release's own code runs as `zab-files`
  and `zab-files-selftest` (below). Its parts:
  - **The request and the release** (PRs #1118 and #1119). The helper reads the admin server's
    request over HTTPS, with no proxy or redirect, and checks it: its host, a plan and nonce
    taken once, an expiry at most 30 minutes ahead, a release of `update.toml`'s kind and newer
    than the one that runs. It fetches that one tag from the public repository over HTTPS,
    anonymously, verifies it against `/etc/zab-files/allowed_signers`, which no release
    changes, and holds its commit and `files_tree` to the request's. Then it stages the
    release's files into `/opt/zab-files.new`, as the hand update does.
  - **The staged checks** (PR #1120): README steps 4 and 5, unattended. It builds the venv from
    `requirements.txt`'s hash-pinned wheels (`--require-hashes --only-binary :all:`), runs the
    import and render check as `zab-files`, then starts the staged server on port 8081 from the
    release's own unit. Against that server it runs the selftest as `zab-files-selftest`, which
    pushes with that user's deploy key (`/etc/zab-files/selftest/id_ed25519`) to
    `update.toml`'s `scratch` repository, GitHub's host keys pinned
    (`workshop/adminserver/github-known-hosts`); then the gone check, and a share's round trip.
    The staged server is removed whatever the result, and the running service is never
    touched.
  - **The switch, and the rollback** (PR #1121): README steps 6 and 7. It saves the running
    unit, swaps the directories and restarts the service once. It then checks the unit,
    `files.css`, the journal and the selftest against `https://<host>`, and rolls back by
    itself if any of them fails; a rollback that fails is `broken`, the one case left for
    break-glass SSH. 5½ minutes later it reports the first gone and share checks, and never
    rolls back over them. Every run first finishes a switch or rollback that was cut between
    its renames.
  - **Its record and its status** (PRs #1121 and #1123). Each request leaves a line in
    `/var/lib/zab-files-update/deploys.jsonl`. `status/status.json`, which the host's Caddy
    serves at `/_zab/update/status.json`, holds the running release, its commit and
    `files_tree`, and the last plan's phase, in fixed words; a host with the helper and no plan
    yet says `ready`. It holds no snapshot SHA, repository name or token.
  - **Its units** (PR #1123): `zab-files-update.service`, a oneshot in a sandbox that writes
    only `/opt`, the two unit directories, the staged server's cache and store, and its own
    state, with the capabilities its operations use, and never reads the GitHub token (no
    boundary against the helper itself, which writes units); `zab-files-update.timer`, every
    minute; and `zab-files-update.conf` (tmpfiles.d), which keeps the staged server's
    directories in place.
- **`zab-files.service` moved to `workshop/adminserver/files-host/`** (#993, PR #1120;
  DECISIONS D31): root starts what it says, the staged server's too, so it is a privileged file
  now, which the deployer reads at signing. The files host README installs it from there (§2,
  and *Updating a running server*, steps 5 and 6). An update by hand from a release before
  this one takes the new release's path, which its own README names.
- **The one-time bootstrap** (#993, PR #1124; #1132, PR #1134; `workshop/files/README.md`, *The
  in-band update's bootstrap (once)*): one block to paste in the last SSH session, with its
  expected output.
  - It checks every value as the helper does, and that the session logged in with the
    dedicated key (from sshd's own log line for this connection), then creates
    `zab-files-selftest` and its deploy key, writes `update.toml` and `allowed_signers`
    (SECURITY.md's line, its fingerprint checked), and installs the units, the tmpfiles.d and
    the privileged `zab-files.service`.
  - Caddy's new file is validated, installed with the old one kept, and checked (Caddy active,
    `files.css` answering); on a failure the old file is put back. A rerun restarts nothing.
  - It stops the timer, waits for a run under way to end, starts the helper once, and takes
    the status, read at its URL, after that run alone: `ready`, or, run again, the last plan's
    end. A run that failed only to read its request still counts, so the bootstrap needs no
    admin server; any other failure stops the block before `authorized_keys`. The timer runs
    again on every way out. It then says what the request URL answers: `ok` for a 404 (no
    request) or a 200 (one served), and a warning for anything else, since `update.toml` can't
    change once port 22 is closed.
  - Last, it reduces `authorized_keys` to the dedicated key alone, keeping the file as it was
    beside it, and prints the deploy key's public half for the scratch repository's deploy
    keys, with write access. The README then has a fresh login with that key alone, from
    another terminal, and the `cp -p` that puts the keys back if it fails.
  - It runs again without changing what is done, and stops before anything changes when a
    value or the session's key is wrong. A test files host takes an `sslip.io` name, so that
    it gets a certificate as production does.
  - Break-glass on the host, later, begins by disabling and stopping the timer, and ends by
    enabling it (PR #1129).
- **The files host's bootstrap installs the release on a host without the update helper**
  (#1139, PRs #1143, #1144, #1145 and #1146; `workshop/files/README.md`, *The in-band update's
  bootstrap (once)*): no update by hand comes before it. The block takes one more value,
  `RELEASE`.
  - On a host whose running release has no helper (zab 0.2.18 or later, installed or updated
    by hand), the block fetches that tag from the public repository, anonymously, and verifies
    it with git against `ALLOWED` before anything changes: an annotated tag signed by that key,
    of that name and kind, with that version in its `pyproject.toml`, of a release that has a
    first install (this one or later).
  - It then takes the release's helper alone from the tag and runs its new
    `workshop/adminserver/files-host/first.py` as root, which runs the install in a transient
    unit of its own, `zab-files-first-install.service`, with every `[Service]` setting of the
    release's `zab-files-update.service` but its command (#1148): the update unit's sandbox,
    capabilities, umask and deadline, so that its staged checks reach no more of the host than
    an in-band update's. It prints the install's lines from the journal as they come, and ends
    with its exit. The install fetches and verifies the tag again with the helper's own checks
    (it must be the tag the block verified) and installs it with an in-band update's code: the
    staging, every staged check, the switch, the checks after it and the rollback by itself,
    with the same status and record: the host's status names the release, its commit and its
    `files_tree`. An admin server that reads that status (one with `files_host_url`, and
    `console_url` for the verb) and runs that release then says `up to date` in `!version`, and
    has nothing to change for `!upgrade-files` of it. A server without `files_host_url`, which
    the bootstrap doesn't need, shows no files-host line and refuses the verb, as before.
  - Where `python3-venv` is missing, the block installs it from the distribution's archive,
    as the update by hand does, once the tag and the floor hold (#1149, #1155): no stop for it.
  - While the selftest's new deploy key can't push to the scratch repository, the first paste
    tries nothing and ends with that key: add it on GitHub, then paste again. The scratch
    repository is a dedicated one, never a participant's: the host's key writes to all of it.
  - A failure leaves what ran serving, unless the rollback itself fails: that end is
    `broken`, and the host may not be serving. A paste again comes first: the helper's next
    run puts right what it can. The README says what is then repaired by hand, in which exact
    state, and what is left alone. A lost SSH session, or Ctrl-C, ends no install: its unit
    goes on to its end, a paste meanwhile stops at its first step with nothing changed, and the
    paste after finds it done. An install cut (its unit stopped, or killed) is put right by the
    next paste. One paste runs at a time. logind's `KillUserProcesses` is no prerequisite.
  - A host that has the helper is bootstrapped as before; a paste after the first now asks for
    `files.css` before it goes on. A host that runs a release before 0.2.18, a candidate of
    0.2.18 included, or one whose version file doesn't name its release, is updated by hand
    first: the block asks the release's own `first.py` (`--floor`) before it changes
    anything, and *Updating a running server* stays, as the route by hand.
  - On a bootstrapped host that route is break-glass (#1149, PR #1159). Its gate (the
    helper's timer stopped, a run under way ended, no switch or rollback left unfinished) is
    one chain, which says `none` only when each step worked. After a change by hand, its step
    8 moves the helper's status aside, once the admin server serves no request, before the
    timer runs again, so that `!version` reads what runs and not what the helper last
    installed; while a request is served the timer stays off. *Rollback* says what a rollback
    to the release before a first install leaves (the helper's units with no helper), and how
    that host is bootstrapped again, the helper's record of the requests it took kept.
- **Live links** (#1109, PR #1110), in 0.2.23's notes as deployed later: this is the release a
  files host gets them with (upgrade notes).

**Workshop scripts and the admin bot**

- **`!upgrade-files vX.Y.Z`** (#993, PRs #1125 and #1126; ADMIN §1.6): the files host updated
  from Zulip, on the global admin bot, requested by a deployer or a global admin and approved
  by one deployer, as a server plan. Its plan, hashed whole, checks that the release is the one
  the server runs, with its deploy record's commit and `files_tree`, and that the host answers
  with its helper and no update under way; a host that runs that code already gets no plan
  (`☑`). The apply serves the request at the admin server's `/_zab/files-host/request.json`
  (new: `files_host_url` in admin.toml, `https`, or `http` on an rc server; and the request's
  directory, `/var/lib/zab-files-request`), follows the host's status every 30 s for 20 minutes
  at most, with each phase in the progress message, checks `files.css` and the commit itself,
  and withdraws the request. The host's own helper checks and installs the release.
- **`!version` says what the files host runs** (#993, PR #1127), on a server with
  `files_host_url`: `files host: zab vX.Y.Z+<commit> · up to date`, `· differs` (another
  `files_tree` than the server's own release's), `· unknown`, with `· updating (<phase>)`
  during a run, or `files host: no answer`. Each plan's end that a bot reads there, or after an
  `!upgrade-files` plan, goes into the audit chain once, as a `files_upgrade` record (ADMIN
  §2.8), each value checked.
- **`!upgrade-server`'s plan says whether the release changes the files host's code** (#993,
  PR #1117). `workshop/adminserver/files-host-paths` lists that code: `workshop/files`,
  `src/zab/workspace/__init__.py` and `denylist.py`, and, with the helper, its directory, the
  tag checks it imports and GitHub's host keys. The list is a privileged file. Its
  `files_tree`, the SHA-256 of `git ls-tree` of those paths, goes into each install's line of
  `deploys.jsonl`, and the plan's line `files host: its code changes since <running>` or
  `unchanged`, compared with the running release's, names it. deploy.sh refuses a release
  whose list names a path it lacks, before the release is built or installed.
- **The tag checks are one module for both hosts** (#993, PR #1118): `!upgrade-server`'s
  helpers' checks of a release's tag (annotated, of a commit, its own name the one asked for,
  signed by a key of an `allowed_signers` file, of the release pattern, with a `pyproject.toml`
  of that version) moved unchanged into `zab.admin.tagcheck`, standard library alone, which
  the files host's helper runs too. It joins the privileged list.
- **Fixes to the above** (#993, PR #1129): a broken status that the helper's next
  run finds whole says `ready` only once `zab-files` passes its checks; an `!upgrade-files`
  apply that reads its own plan's `ready` says the run was broken and recovered since;
  admin.toml's loader never shows a refused `files_host_url` or `refserve_url`, which could
  hold a credential; `files_upgrade` records name their `unread` keys (ADMIN §2.8), and a
  missing phase reads as another missing key.
- **`!set-server files_host_url=https://<host>|none`** (#1142, PR #1151; ADMIN §2.11): the
  files host's address set in `admin.toml` from Zulip, not by SSH, on the global admin bot,
  requested by a deployer or a global admin and approved by one deployer, as a server plan
  hashed on its dry run with `admin.toml` among its inputs, so that a change of the file in
  between makes it STALE. It sets that top-level key alone; any other is refused by its name,
  never its value. The value is held to the loader's own rule at the request, again at the
  apply, and by the root config helper, which adds, rewrites or removes the one line before the
  first table, keeps `admin.toml.bak`, and records the change in `changes.jsonl`, which the
  audit chain copies. The bots then restart, and `!version` shows the files-host line.
- **`push_config.py --row-setting SLUG:KEY=VALUE`** (#1147, PR #1152; `workshop/admin/README.md`
  §2.4): one selected row's own value of `steer`, `multi-party`, `raw-log`, `unmentioned` or
  `claude-effort`, in place of its flag's, for that run alone. Each such row has a line of its
  own among the run's first, which a plan's dry run shows, and a line after the efforts line
  says the raw log's mode, `claude raw log: off (…)`, so that those lines say all five; a
  release without a key reads it as the flag would be read. The admin bot passes it once it
  keeps each row's settings, the next entry (#1153).
- **A rollout keeps the settings it doesn't name** (#1147, PR #1153; ADMIN §3, actions 4 and 7;
  ORGANIZERS §3.5; DECISIONS, 2026-12-01). `steer=`, `multi-party=`, `raw-log=`,
  `unmentioned=` and `claude-effort=` were written back to their defaults by every rollout that
  left them out. Now each row keeps the value its own record has: one named by a rollout of
  the row, `all` included, stays until a rollout names it again, and one never named follows
  the release's default. A row with no record takes the workshop's, which `!adopt-spare` also
  gives a spare and makes its record. The bot passes a named value that not every row has as
  `--row-setting`. The ledger keeps each row's record from every rollout's and
  `!adopt-spare`'s `apply_start`, whose new `settings` field, in `apply_end` too, gives each
  row's named values (ADMIN §2.8). A record from an earlier release is read as its code
  applied it, every setting it left out back to its server release's default, which is what
  the VMs have on the rows it reached (on others its values aren't confirmed). So the first
  rollout under this release keeps each named value still in effect
  after the row's last earlier rollout; one that a later earlier rollout of the row set back to
  the default stays there until named again. A value that follows the default changes only
  where the default did: on a row last rolled out before v0.2.23, `unmentioned` `all` becomes
  `last` (only on a release that has it, 0.2.19 or later) and Claude's effort `high` becomes
  `medium`.
- **`!status` says the rows' settings on record** (#1147, PR #1160; ADMIN §3, action 6;
  ORGANIZERS §3.6): a line under its table gives the five settings a rollout writes as the
  bot has them for the rows read, `(named)` or the release's default, with the rows that
  differ; lines under it name a row with no readable rollout on record, the values not
  confirmed on a VM, and what a spare gets, or that `!adopt-spare` is refused for now. From
  the record; a VM changed outside the bot can differ too, and reading each VM's config is
  #1163.
- **A rollout's plan says what its settings change** (#1147, PR #1157; ADMIN §3, action 4;
  ORGANIZERS §3.5). Its first note: `**Settings** (kept since 0.2.24, #1147): no change on any
  row from the record.`, or `from the record, <n> of <m> rows change, below.` with the other
  counts (`… has no readable record`, `… not confirmed`, `… set back before 0.2.24`), and the
  values every row then has. Under it, a line for each
  kind there is: `**Changes:**`, each setting old → new on its rows, `(named now)` or `(the
  release's default changed)`; `**No readable rollout on record**`; `**Not confirmed**`, values the
  record can't confirm on the row's current VM (a rollout cut short, or a teardown since);
  and `**Set back before 0.2.24:**`, a named value back at its default after an earlier
  rollout, said once. `!adopt-spare`'s plan names the settings the spare gets.

**Docs**

- SPEC and ADMIN describe v0.2.24.
- ADMIN: §1.6's *The files host's update*, with what the server holds, the plan, the apply,
  what the host does and what it trusts, and the first install on a host without the helper;
  §1.3's row for the request; §2.2's rows for `!upgrade-files` and `!version`; §4.3's one path
  besides the console; §7's row for A28. §2.11, `!set-server`, and §7's row for A29 (#1142).
- ORGANIZERS: `!version`'s files-host line (§1.3); `!upgrade-files` among the commands that may
  answer `☑` (§2.3), with its 30-minute limit (§2.4), and in the commands' table.
- BOOTSTRAP §7.2's template has `files_host_url`, which §13.4 leaves to `!set-server`, before
  a downgrade below 0.2.24 too; SPEC §10.7 says how the files host's code is updated.
- `workshop/files/README.md`: *Updating a running server* is the route by hand, for a host
  before 0.2.18 and for break-glass; on a host bootstrapped already it begins by stopping the
  helper's timer and asking whether a switch or a rollback was left unfinished, and turns the
  timer on again at its end. It says when an update is due, stages the helper and installs the
  unit from its new path. *The in-band update's bootstrap (once)* is new, for
  a host with the helper or without it, with each paste's output, what each `stopped:` means,
  the repair of a `broken` end, and the break-glass that follows it. §4 advises a dedicated
  scratch repository, which the bootstrap needs.

**Tests and CI**

- **The admin end-to-end scenarios A6, A20 and A25 check the kept settings** (#1147, PR #1157;
  ADMIN §7): each rollout plan's first note; in A6, a row's own `raw-log=meta` kept by a
  rollout of `all` that doesn't name it, passed as `--row-setting`, and each VM's config after
  it; A25's plan of a stopped VM saying no change; A20's `!adopt-spare` naming the workshop's.
- **The admin end-to-end scenario A28** (#993, PR #1128; #1132, PR #1134; ADMIN §7), on a test
  files host bootstrapped with the README's own block: an `!upgrade-files` that names another
  release than the server's, refused at its plan; one whose signer the host doesn't know, which
  the host refuses, the reason read from the host's own record; a run killed at its switch,
  which the next run's recovery puts right; then a good release candidate, `done`, with
  `!version`'s `· up to date` and the `files_upgrade` record. Before it changes anything, it
  checks that the public test repository has the server's release at its deployed commit.
- **Offline:** the helper under a prefix, with a `systemctl` stub, real git and throwaway
  signing keys: its refusals, each step's failure with its rollback, and a switch or rollback
  cut between its renames; the README's own bootstrap block, run with bash under a root that
  stands for `/`, a rerun and its `stopped:` cases included; `upgrade_files.py` against a
  stand-in for the files host, its request read back with the helper's own parser; and
  `!version`'s line with the status's copy into the audit chain.
- **Offline, for the first install** (#1139, PRs #1143, #1144, #1145 and #1146): `first.py`
  under a prefix, a host of 0.2.19's layout taken to the release; each refusal of the tag, of
  the floor and of the key, with nothing changed; a failure at each stage, a cut switch and a
  rollback that fails, with the old release serving or the README's repair; and the README's
  block on such a host, its two pastes, a paste beside another, a lost session and its
  `stopped:` cases. The end-to-end harness's block takes `RELEASE`.

## 0.2.23

What is new since 0.2.22: what a workshop's participants met on Nov 21, above all their usage
limits. A Claude turn waits for its MCP servers, so that their tools no longer leave and rejoin
the prompt cache at every turn (#1095); a session runs at most one report turn in a row, and
none for a job under 2 minutes (#1097); `!btw` reads its session's context from the prompt
cache rather than writing it again (#1096); a message without a mention goes to the agent the
topic last named, and new Claude sessions start at effort `medium` (#1098); each turn's tokens
show in its ✅ Done line, and `!usage` counts each turn once (#1099, #1105). Also `!model`,
`!effort` and `!stop` that wake a sleeping VM (#1089); Claude's auto memory per topic (#1113);
live share links, a fixed URL that opens the newest version of a share, once the files host is
updated (#1109; upgrade notes); a Claude turn's first status that names its model (#1085); the
console without the rows `!roster remove` took out (#1083); and documentation. Each change cites its issue and then its pull request.

**Upgrade notes.**

- **The files host is not updated in this release** (#1109, #993): it keeps v0.2.19's code,
  which serves no live links, until #993 updates it in-band, from Zulip. Until then
  `zab share --live` gets a 404 from the host's recheck and fails, saying the files host may not
  serve live links yet; a plain `zab share` works as before. The agents' instructions mention
  live links, so an agent may try one and report that message. #1110's code for the host (*The
  files host*, below) is in this release's tree, deployed later.
- **The upgrade from 0.2.22 is in-band, and published in one command** (#991; ADMIN §1.6,
  BOOTSTRAP §13.4), as 0.2.22's was: 0.2.22's own `workshop/adminserver/upgrade.py v0.2.23
  --commit <commit> --review-sha256 <the review's SHA-256> --publish`, from its checkout, then
  `!upgrade-server v0.2.23 sha256=<the review's SHA-256>` to the global admin bot, whose plan
  names the plans in flight on every bot and takes one deployer's approval. The deploy takes no
  new `admin.toml` key, and changes no IAM policy and no unit: `workshop/adminserver/` is
  unchanged, and so is the list of release paths.
- **Two workshop defaults change for participants at the rollout** (#1098, PR #1103; SPEC
  §4.5, §5.3), to save their usage:
  - **A message without a mention goes to the agent the topic's last mention named,** or to both
    in a topic where none has been named yet, such as a new topic's first message
    (`bridge.unmentioned = "last"`, #878). Until now it went to both agents. So after
    `@claude …`, a participant's follow-ups stay with Claude until they name Codex, and Codex
    starts no session of its own in that topic. A participant who wants the old behavior sends
    `!unmentioned all` to either bot in a direct message, which holds for their VM across stops,
    wakes and later rollouts; one who has already sent `!unmentioned last` or `!unmentioned all`
    keeps that choice. Channels with other people still need a mention, as before.
  - **New Claude sessions start at effort `medium`** in place of `high`. Codex's stay at `high`.
    A session started before the rollout keeps the effort it had, and `!effort high` in a topic
    changes that session's.

  An organizer who wants the old defaults for a workshop gives `!rollout` the new words
  `unmentioned=all` and `claude-effort=high` (ORGANIZERS §3.5), at every rollout: like `steer=`,
  they don't stick, and `!adopt-spare` replays the last rollout of `all`'s. The defaults are
  `push_config.py`'s, which runs from the admin server's release: from the server's upgrade on,
  a VM that `!adopt-spare` gives a late joiner gets them even before the fleet's `!rollout`, and
  so does a rollout of an older release that has the key (0.2.19 and later).
- **Claude's auto memory is now per topic** (#1113, PRs #1114 and #1115). Each topic's session
  starts with an empty memory directory of its own, sessions already open at the upgrade
  included: their next turn no longer sees the notes they shared. The repository's shared
  directory of earlier versions, `~/.claude/projects/<repository>/memory/`, is left as it is: it
  can't be split by topic after the fact, and no session reads it any more. The rollout also
  replaces the agents' instructions' managed block, and the participant's section's intro where
  it is still, byte for byte, one zab wrote before (below).
- **A Claude turn waits up to 30 seconds for its MCP servers** before its first request (#1095,
  PR #1100). The wait ends as soon as every server has connected or failed, so it costs a turn
  the time its servers take to connect; only a server that hangs makes every turn
  of its sessions wait the 30 seconds. `!btw` waits the same way, and now starts the session's
  MCP servers (#1096).
- **Claude's `!usage` token totals restart** (#1105, PR #1107): the totals recorded before the
  upgrade counted a resumed session's earlier turns again at every turn. Until a session's next
  turn, `!usage` shows no totals for it and says why; from that turn on it counts each turn once,
  and says since when.
- **Background jobs** (#1097, PR #1102): a job that ran less than 2 minutes now gets no report
  turn of its own (`[jobs] report_min_minutes`, new, default 2), and at most one report turn
  runs in a row. A job that runs across the upgrade takes the default threshold.
- **A rollout of an older release after the server's upgrade** writes the new defaults too
  (above), and keeps the new agents' instructions, which the server's release writes. A bridge
  older than 0.2.23 reads the repository's shared memory again, as before, and leaves the topics'
  directories, `~/.claude/zab-memory/`, as they are; a completion waiting to be posted across
  such a rollout is still posted, without its tokens line (#1099).

**Changes since 0.2.22**

**The bridge, on the participants' VMs and your own machines**

- **Claude turns wait for their MCP servers** (#1095, PR #1100; SPEC §9.1, §9.10). With
  stream-json input, Claude Code 2.1.311 sends a process's first request without waiting for the
  MCP servers to connect, so a short turn ran without lean-lsp's tools, and each turn's
  conversation recorded their removal and return: about 2.4k tokens of cache write a turn. A
  turn, a resumed one and a fork's included, now runs with `CLAUDE_CODE_MCP_STARTUP_WAIT_MS=30000`,
  which holds the first request until no server is still connecting, for at most 30 s, the CLI's
  own connect limit; a failed server ends the wait at once. The model check runs without it. The
  variable is undocumented, so DECISIONS' verification log has a row to check again at every
  pin bump, and a live test fails if a pin stops honouring it.
- **Fewer report turns** (#1097, PR #1102; SPEC §7.14, §5.2; DECISIONS D45, superseding D44 J1's
  cap). At most one report turn runs in a row in a session without a person's message, in place
  of three: further reports wait as the `[zab: background jobs]` note at the head of the person's
  next turn. A batch of jobs that all ran less than `[jobs] report_min_minutes` (default 2, from
  0 to 10080) gets no report turn of its own: its end post still goes out, and ends "Send a
  message to have `<the agent>` report on it." A short job that ends with a long one is reported
  in the long one's turn. `zab job start --report` asks for a report turn however short the job runs
  (the cap still holds); what `start` prints names the threshold. The agents' instructions and
  the quickstart say what a report turn is and costs.
- **`!btw` reads its session's context from the prompt cache** (#1096, PR #1104; SPEC §9.10,
  §7.13). Claude's side question ran with `--tools "" --strict-mcp-config`, which changes the
  request's tool list, the head of the cached prefix, so it wrote the whole context to the cache
  again: about 50k tokens on a 50k session. It now sends the request of its session's turn, with
  the same tools, MCP servers, connectors and request flags, and still runs no tool: its
  `--settings` add the ask rule `*` and turn off the sandbox's automatic allow, it runs in
  `dontAsk` with `--permission-prompts none`, and every tool use is refused. Measured on the
  pinned CLI: a cache write of 513 tokens where it was 23,052. What was tried, and what wasn't
  (managed settings, plugins), is in DECISIONS (2026-11-21). `!usage`'s line on cache writes
  (#1099) no longer counts `!btw` among what rewrites the context.
- **Each turn's tokens in its summary** (#1099, PR #1101; SPEC §4.9, §4.6, Appendix B.2). The ✅
  Done status, and ⏹ Stopped and ❌ Failed, get a second line in the same final edit, such as
  `Tokens: in 60 · cache write 15.3k · cache read 179.5k · out 1.4k`, where `in` is the fresh
  input. Claude's counts are the turn's own, its sub-agents' calls included; Codex's are the
  thread's totals at the turn's end less those at its start, with no cache write. No line comes
  when the backend reported nothing. Claude's `!usage` says since when its totals count, and
  that cache writes cost most. `TokenUsage` gains `cache_read_tokens` and `cache_write_tokens`,
  and `Usage` `totals_since`, all optional (`src/zab/core/types.py`).
- **`!usage` counts each turn once** (#1105, PR #1107; SPEC §4.6, Appendix B.2). Claude Code
  restores a session's earlier counts into a resumed process's `modelUsage`, which the session's
  totals added again at every turn. The parser now takes, per model, what was restored at the
  process's first result, and the totals add each turn's own counts. Totals written before are
  left out, and restart at the session's next turn (*Upgrade notes*).
- **`!model`, `!effort` and `!stop` on a sleeping VM** (#1089, PRs #1090 and #1092; SPEC §7.8.1,
  §7.3, §4.6). A command that woke the VM reached a session the bridge hadn't reopened yet:
  Claude's answered "KeyError; use !status to retry" and put the session in `error`. The three
  commands now wait for the session's reopen under the waiting notice a prompt gets, then answer
  in send order with the prompts caught up beside them; the notice ends struck out. A failed
  reopen gives the notice that says what unblocks it, and a backend down keeps the command
  waiting. Held commands from a message survive a restart of the bridge, and `!detach` drops
  them.
- **Each Claude topic has its own auto memory** (#1113, PRs #1114 and #1115; SPEC §9.1). Claude
  Code keeps auto memory, whose `MEMORY.md` every session loads into its system prompt, per
  repository, so what the agent noted in one topic showed up in every other topic of that
  repository, each in its own worktree. A turn now passes `autoMemoryDirectory` = `<account
  dir>/zab-memory/<zab session id>` in its one `--settings`, beside the commit attribution:
  outside the worktree, so never committed or served, and the same across a bridge restart, a
  reopen and a resume. A new session in a topic (after `!detach`, or by `!attach`) starts with an
  empty one; a `!fork` starts with a copy of its parent's, as with its conversation and files.
  `!btw` passes the turn's directory too, and so does the card's terminal resume command
  (`claude --settings '{"autoMemoryDirectory":…}' --resume <id>`). Claude Code 2.1.311 writes
  there without a prompt in `bypassPermissions` and in `dontAsk` (DECISIONS). Codex's memories
  feature is off in its pinned version (0.169.1), and stays off.
- **Live share links** (#1109, PR #1111; SPEC §10.7): `zab share --live NAME PATH…` makes a share
  and moves the live link NAME to it, a fixed URL, `…/<repo>/live/<token>/…`, that always opens
  the newest version, for a project dashboard. The token is made at the name's first run, as a
  ref of the repository, and read back from GitHub at each later one, on any VM. `--revoke NAME`
  revokes the link with every version shared under it; `--list` shows the live links first. The
  agents' instructions and the quickstart say how to ask for one.
- **A Claude turn's first status names its model** (#1085, PR #1086; SPEC §9.1, Appendix B.2).
  It read `model default` until `system/init` named one, a repeat the edits' gap (§4.9) could
  hold for a minute, while Codex's named its model from the start. It now names the model zab
  expects: the last turn's resolved name while the session's model is unchanged, else the
  argv's `--model`; init's name still replaces it.

**The files host**, deployed later, with #993 (upgrade notes)

- **Live links** (#1109, PR #1110): `GET /<repo>/live/<token>/<path>` redirects (302,
  `no-store`) to the share the link names now, from the server's own copy; an unknown or revoked
  token gets the plain 404. `POST /_zab/recheck/<repo>/live/<token>` moves or revokes a link at
  once; the hourly check does too. A move has limits of its own (4 a minute for each
  repository), and no repository spends more than 30 of the share rechecks' 120 an hour, so that
  revocations elsewhere always work. `server.py shares` lists live links, and `unshare` revokes
  one with its shares. *Updating a running server*'s step 5 probes a live link.

**Workshop scripts and the admin bot**

- **The agents' instructions keep a topic's notes in the topic** (#1113, PRs #1114 and #1115).
  The participant's section of `~/.codex/AGENTS.md`, which every session of every topic and
  repository loads, is now only for facts about the participant and standing instructions meant
  for every topic; notes about one topic's work go in a notes file in its worktree, committed
  with the work, or, for Claude, in its auto memory, now the topic's own. The old line "Don't use
  your own memory feature" goes; Codex is told to leave its memories off. The managed block
  changes at the next `!rollout`, and so does the participant's section's intro where it is
  still, byte for byte, one zab wrote before (`OLD_INTROS` in `agent_instructions.py`), which
  sent every "remember" to that file; an intro the participant edited, and their notes, stay as
  they are. The instructions also say what a report turn is (#1097) and how to ask for a live
  link (#1109).
- **The workshop VMs default to `unmentioned = "last"` and Claude's effort `medium`** (#1098, PR
  #1103). `push_config.py` writes `bridge.unmentioned = "last"` for a release that has the key
  (0.2.19 and later) and `[backends.claude].defaults.effort = "medium"`; the dry run, and so a
  `!rollout` plan, says both: `unmentioned: last (…)` and `default efforts: codex high, claude
  medium (…)`. `--unmentioned all|last` and `--claude-effort LEVEL` (`low`, `medium`, `high`,
  `xhigh`, `max`) write others; `--unmentioned` named for a release without the key is refused.
  `!rollout` takes them as `unmentioned=` and `claude-effort=`, which `!adopt-spare` replays, so
  `unmentioned` and `claude-effort` are now reserved slugs. The bridge's own default stays `all`,
  for machines outside the workshops.
- **The console leaves out the rows `!roster remove` took out** (#1083, PR #1084; ADMIN §3.1a),
  while they have no VM, as it does a retired row: their `no VM` entries, and their `!launch`
  helpers, are gone from its tables and counts. A row with a VM is still listed from EC2.
  `!roster show` and the bots' fleet read the mark through the same function, unchanged.

**Docs**

- SPEC and ADMIN describe v0.2.23.
- The quickstart describes the new defaults (#1098, PRs #1091 and #1103): a message without an
  @ goes to the agent last named in the topic, or to both where none has been named yet; a
  bullet **To have both agents answer** gives `!unmentioned all`, and the commands table has a
  row for both values, `last` the default; a command without an @ goes where a message without
  one would; new Claude sessions start at `medium`; and a wake's ⏰ may come from a bot that then
  stays silent, the other having been named last. It also says what `!usage`'s numbers mean
  (#1099), what a report turn costs (#1097), and how to ask for a live link (#1109).
- DECISIONS: D45 (#1097); the decisions on `!btw` (#1096) and on live links (#1109), both
  2026-11-21; verification-log rows for the MCP wait (#1095), `!btw`'s request and its refused
  tools (#1096), Claude's auto memory and Codex's memories (#1113), and an open one on the
  `modelUsage` key of a `[1m]` model (#1105).

**Tests and CI**

- **End-to-end parts for this release's changes,** run on a test VM: scenario 10's
  `test_waker_command`, `!effort` to both bots of a stopped VM, each answered after its wake,
  with a held prompt after it (#1089, PRs #1090 and #1092); scenario 18's part 7, a short job
  with no report turn, and part 2 with `--report` (#1097); scenario 12's `test_btw_claude_limits`,
  a `!btw` asked to write files that writes none (#1096); scenario 1's memory part, a note in one
  topic that another topic of the same repository doesn't see, with a control (#1113); and
  scenario 9's `test_live_share_link`, a live link the agent makes, moves and revokes (#1109),
  which fails against the files host until #993 updates it, and is accepted so for this release.
- **A live test of the MCP wait** (#1095, PR #1100; `ZAB_LIVE=claude`): two turns in a scratch
  project whose MCP server takes 4 s to connect, which find it `connected` with the bridge's
  environment and `pending` without the variable.

## 0.2.22

What is new since 0.2.21: newer agent CLIs on the participants' VMs, Codex 0.169.1 and Claude Code
2.1.311: a release now pins them, and its rollout brings every VM to its pins (#1066), so that
participants get the Codex models that 0.157.1 can't see; and the workshops' default models,
`gpt-6.2-astra` and `claude-fable-5-2` at effort `high` (#1074). Also a `!new` that can't start a session
says so (#987); a Claude model that needs usage credits counts as unavailable (#1077); a VM's
config is installed only once its release is (#996); an image can be built with a newer Codex
(#1062); the contract tests check Codex 0.169.1's schema (#1069); and documentation. Each change
cites its issue and then its pull request.

**Upgrade notes.**

- **The upgrade from 0.2.21 is in-band, and published in one command** (#991; ADMIN §1.6,
  BOOTSTRAP §13.4). 0.2.21's own `workshop/adminserver/upgrade.py v0.2.22 --commit <commit>
  --review-sha256 <the review's SHA-256> --publish`, from its checkout, pages the review by
  0.2.21's `deploy.sh`, signs the tag once you type the version, exports and publishes the
  release, and prints the line to send to the global admin bot, `!upgrade-server v0.2.22
  sha256=<the review's SHA-256>`, whose plan takes one deployer's approval. That plan names the
  plans in flight on every bot (#989), so no `!plans` round comes first. The deploy takes no new
  `admin.toml` key, and changes no IAM policy and no unit: of `workshop/adminserver/`, only
  `release-paths` changes, which now installs `workshop/admin/agent_clis.py` (#1066). The files
  host has nothing to deploy: `workshop/files/` and `zab.workspace` are unchanged.
- **A rollout brings each VM's agent CLIs to the release's pins** (#1066, below; SPEC §8.3): Codex
  0.169.1 and Claude Code 2.1.311, where VMs from the images of October have 0.157.1 and 2.1.283.
  Where Codex is replaced, the rollout restarts the VM's Codex daemon onto it, with or without
  `restart-codex`, and a Codex turn running then ends: roll out at a quiet time, once the plan's
  status table shows no running turn. Claude turns run the new Claude Code from the bridge's
  restart, as at every rollout. A failed download or check fails that VM's row and leaves its CLIs
  as they were. The previous versions stay on the VM.
- **A rollout of an older release leaves the CLIs as they are** (#1066), **and writes no default
  model** (#1074): 0.2.21 and older name no pins and no models, so `!rollout v0.2.21 …` installs
  that bridge beside Codex 0.169.1 and Claude Code 2.1.311, with `effort = "high"` alone in its
  config, as before; a session started on 0.2.22 keeps the model it stored, and `!model ""` in
  its topic puts it on the agent's own.
  Going back to the old CLIs is a deployer's change on the VM: the links `codex` and `claude` in
  `~agent/.local/bin` pointed again at the previous versions, which the VM keeps, then `zab
  service install` and a restart of the bridge, which the next rollout of a release with pins
  undoes.
- **New topics start on the default models; existing ones keep theirs** (#1074, below; SPEC §5.3,
  §7.2 step 2). After the rollout, a new session takes `gpt-6.2-astra` or `claude-fable-5-2`, at
  effort `high`. A session that already exists keeps the model and effort it had, across the
  rollout's restart and every later one: `!model gpt-6.2-astra` (or `!model claude-fable-5-2`)
  in its topic switches it. A Claude account that can't use Fable 5.2, such as one where it
  needs usage credits (#1077), starts new Claude sessions on Claude Code's own default, and so
  does a VM whose Codex is still 0.157.1, after a failed CLIs' step, when its model list loads
  (it has 2 seconds); where it doesn't, the new Codex session keeps `gpt-6.2-astra`, which that
  Codex can't run, and `!model ""` in its topic puts it on Codex's own default. The models are
  the release's, in its `zab/pins.py`, so a rollout of an older release writes none (above).
- **On your own machines,** `zab doctor` warns where Codex isn't 0.169.1 or Claude Code isn't
  2.1.311, a warning and not a failure. A rollout changes only the VMs' CLIs.
- **A new image** gets the pinned CLIs, which `build_ami.py`'s defaults now are (#1062, #1066). A
  VM from an older image gets them at its next rollout.

**Changes since 0.2.21**

**The bridge, on the participants' VMs and your own machines**

- **A `!new` that can't start a session no longer drops its prompt without a word** (#987, PR
  #1056; SPEC §4.6), in the two cases #985 left. An unmentioned `!new <prompt>` in a topic where
  both agents already have a session reached both, and both stayed quiet: now the bot first by
  name (Claude's on the VMs) answers for the topic that it has a Claude session and a Codex
  session, and that the prompt wasn't sent to either. It answers so whichever bot reads the
  message first, and never where an agent without a session took the prompt to start its own;
  one sent while an agent is still starting its session from an earlier message still gets no
  answer (SPEC §4.6). A `!new` in a direct message answered "Unknown command; use !help.": now
  the bot answers that `!new` works in a channel topic, sent in a new topic, and with a prompt,
  that the prompt wasn't sent. #985's answer now also says to mention the agent after
  `!detach`, since a message without a mention doesn't reach it there, and, to a
  `!new --model …` or `--effort …` without a prompt, that `!model` and `!effort` change the
  session's.
- **A configured default model the agent can't use no longer blocks `!new`** (#1074, PR #1075;
  SPEC §7.9, §9.1). The new session starts on the agent's own default instead, with a warning in the log,
  as a configured effort the model doesn't take already did, and then without that effort if
  the agent's own default doesn't take it. Codex can't use a model missing from its catalog.
  For Claude, the model a new session is created with is tried with the short check `!model`
  makes, once per account and model while the bridge runs, so the first new session waits for
  it; a check that can't tell accepts the model, as before, and a completed `!login` has the
  account's models tried again. An explicit `!new --model` or
  `!model` is still refused, and a Claude model the account can't use is now refused at
  `!new --model` too, where every turn of the session failed before. A Claude session keeps its
  model across restarts: one whose model was the agent's own (`!model ""`, a session from
  before a default model was configured, or one that fell back) took the configured default
  model at its reopen before.
- **A Claude model that needs usage credits counts as one the account can't use** (#1077, PR
  #1078; SPEC §7.9, §9.1). On an account where Fable needs usage credits, Claude Code 2.1.311
  answers `claude-fable-5-2` with a 429 and "Fable requires usage credits. Switch to another
  model, …", which the check took for a limit reached, so it accepted the model and every turn
  of a new session failed as `usage_limit`. Now such a session starts on Claude Code's own
  default, as for a missing model, and the answer is kept per account and model; `!model fable`
  is refused, and a turn that meets the answer says the model isn't available on this account,
  both with Claude Code's sentence. A usage limit reached is still one. The kept answer lasts
  until the bridge restarts or a `!login`, even if the account gets credits sooner, and
  `!new --model` uses it too; `!model` checks again.

**Workshop scripts**

- **The workshops' default models** (#1074, PR #1075; SPEC §5.3). A release names them in its
  `zab/pins.py`, 0.2.22 `CODEX_MODEL = "gpt-6.2-astra"` and `CLAUDE_MODEL = "claude-fable-5-2"`
  (Drew, Nov 18), and `push_config.py` reads them from the release it installs, as it reads the
  CLIs' pins, and writes each as `model` in `[backends.codex].defaults` or
  `[backends.claude].defaults`, beside `effort = "high"`, which stays for every release. A release
  that names none, 0.2.21 among them, gets none: its bridge falls back only from an effort, and
  its Claude sessions stored without a model would take the configured one at every reopen. The
  plan's dry run says which (`default models: …`). Claude's is the full name: Claude Code 2.1.311
  resolves `fable` to `claude-fable-5-1`.
- **A failed release install leaves a VM's config as it was** (#996, PR #1057;
  `workshop/admin/README.md` §2). `push_config.py` installed `config.toml` before the
  release, so a failed `uv tool install` left the old release a config written for the new
  one, refused at its next start if it had a new key. The config now goes in once the
  release is installed, at every rollout; the bots'
  keys still go in before it. A config that fails after its release says the release is in.
- **A rollout brings the agents' CLIs to the release's pins** (#1066, PR #1067; SPEC §8.3;
  `workshop/admin/README.md` §2). The pins move to Codex 0.169.1, whose models endpoint offers
  models that 0.157.1's doesn't, and Claude Code 2.1.311. They are in one place,
  `src/zab/pins.py`, with the SHA-256 of each download, read by `zab doctor`, the image build and
  `push_config.py`, which reads them from the release it installs. Before, an image's CLIs stayed
  until the VM was replaced. Right after installing zab and its config, every release rollout
  downloads each CLI whose version isn't its pin, checks its SHA-256 and its `--version`, and
  switches its link in one rename, keeping the previous version (`workshop/admin/agent_clis.py`).
  Codex gets every `bin/` program its package lists, `codex-exec-server` new among them. A failed
  download or check changes nothing on that VM, and fails its row; a step that fails after a
  switch, or whose connection is lost, fails its row with a note that the CLIs may be partly
  replaced, and a rerun finishes it. The bridge, which resolves the links when it starts, runs the
  new Claude Code from the rollout's restart of it on. The Codex daemon's unit names the binary by
  its resolved path, so the rollout's `zab service install` rewrites it and restarts the daemon
  onto the new Codex, with or without `--restart-codex`, ending a Codex turn running then; the row
  says so.

**Images**

- **An image can pin a newer Codex release** (#1062, PR #1064; `workshop/ami/README.md`, "Build"):
  `build_ami.py --codex-sha256` passes the release package's sha256, which `build.sh` checks the
  download against, and is required with any `--codex-version` but the pinned one, which
  `build_ami.py` otherwise refuses before anything is created in AWS. `build.sh` records the hash
  in `~agent/.local/lib/codex-<version>/codex-package.sha256`, and `build_ami.py --smoke`
  checks it there. The package's other `bin/` members come too, where it has them: 0.169.1's
  `bin/codex-exec-server`, which its `codex-package.json` names, and any other `bin/` entry that
  file names. The build's checks and the smoke test require each of those entries to be an
  executable file.

**Docs**

- SPEC and ADMIN describe v0.2.22.
- `docs/testing/codex-workshop-settings.md` has a section for Codex 0.169.1 (#1069, PR #1070):
  read in its source, its configuration still has `check_for_update_on_startup` and
  `mcp_servers.<id>.url`, and an update check still stops first when the former is false.
  DECISIONS' verification log has a row for 0.169.1's schema.

**Tests and CI**

- **The contract tests follow the Codex pin** (#1069, PR #1070; SPEC §8.3, §15.2). Codex 0.169.1's
  app-server schema is committed as `docs/protocol/codex-0.169.1/`, generated as 0.157.1's was
  (`codex app-server generate-json-schema`, without `--experimental`), and the tests that read a
  schema take the pinned version's, `docs/protocol/codex-<pin>/`, and any newer one committed: a
  move of the pin needs its schema, and no test edit. The six fixtures recorded with 0.157.1
  validate against 0.169.1's schema, every message and every result, and so does the scripted
  app-server's wire, with the requests' params closed. 0.169.1 removes no method, and removes or
  retypes no field that zab sends or reads (DECISIONS, 2026-11-18). Nothing is
  recorded with 0.169.1 yet: the end-to-end suite checks it live.

## 0.2.21

What is new since 0.2.20: a participant's disk that grows by itself, online, once it is 85% used
(#998), from the collector's sweep of every running VM (#998); new VMs on an 80 GB root (#998),
whole within minutes of their launch (#1007); a workshop's image and gift step changed from Zulip,
`!set-workshop` (#1043); `!rollout` and `!trust-fix` that start the stopped VMs they need and stop
them again, and one rollout of every workshop from `#zab-admins` (#995); an agent's job killed for
memory that no longer takes the bridge with it, and a smaller image (#997); the waker's journal of
its starts (#1017), and its wakes through a Zulip outage (#1022); deploys that check for the plans
in flight themselves (#989); the maintainer's release in one command, `upgrade.py --publish` (#991);
a job stopped as it starts (#1020); SSH connects retried (#1009); and tests, CI and documentation.
Each change cites its issue and then its pull request.

**Upgrade notes.**

- **The upgrade from 0.2.20 is in-band** (#569; ADMIN §1.6, BOOTSTRAP §13.4), as 0.2.20's was
  from 0.2.19. Review this release with 0.2.20's own `deploy.sh --review <commit> --since
  v0.2.20`. Once its signed tag is in `release_repo` (for the public repository, once the
  release is published there), send `!upgrade-server v0.2.21 sha256=<the review's SHA-256>` to
  the global admin bot, and approve its plan, which takes one deployer. The deploy takes no new
  `admin.toml` key and changes no IAM policy: `render_policy.py` is unchanged, since the
  automatic growth runs with `!grow-disk`'s `ModifyVolume` and the launch's initialization rate
  needs no other permission. Two of the server's units change, the config helper's service and
  path unit, in their comments and `Description=` alone (#1043). The plan and the approval of
  this upgrade are 0.2.20's, so the plan names no plan in flight (#989, below): send `!plans`
  to every bot first, as for 0.2.20. The waker restarts on this release (#1017, #1022). The
  files host has nothing to deploy: what it runs, `workshop/files/` and `zab.workspace`, is
  unchanged.
- **The release is published with its own `upgrade.py`, this once by its `--since`** (#991,
  below; BOOTSTRAP §13.4). 0.2.20's `upgrade.py` has no `--publish`: review this release with
  0.2.20's `deploy.sh`, sign its private tag by hand without pushing it, check it out, then run
  that checkout's `workshop/adminserver/upgrade.py v0.2.21 --since v0.2.20 --commit <commit>
  --review-sha256 <the review's SHA-256> --publish`. From 0.2.22 on, the running release's copy
  reviews, signs and publishes in that one command.
- **Automatic disk growth starts with the upgrade** (#998, below; ADMIN §3.4), in each
  workshop whose entry has an `alerts_channel`: within minutes of the bots' restart, once the
  collector has read it, a running VM whose root file system is 85% used or more grows by half,
  and its line comes in the workshop's alerts channel, topic `disk`. A workshop without an
  `alerts_channel` gets none: `!grow-disk` stays the way there.
- **An existing workshop's image or gift step changes in Zulip** (#1043, below; ADMIN §2.10):
  `!set-workshop <ws> ami=newest` once a newer image is copied into its region's scope, or
  `gifts_step="…"`, from a global admin in `#zab-admins`, in place of BOOTSTRAP §6.5's hand edit
  of `admin.toml` over SSH, which stays the way on an older server.
- **No `!start all` before a rollout or a trust fix** (#995, below; ORGANIZERS §3.5, §4.4): each
  starts the stopped VMs it needs and stops them again. A fleet on 0.2.19 or older takes the
  notes of each release it skipped for its VMs too: 0.2.20's `!trust-fix all` before the rollout
  on a fleet from an image older than 0.2.19's, and `restart-codex` (0.2.19, #830).
- **The bridge's units outlive a job killed for memory** (#997, below). On the VMs, the
  release's rollout rewrites `zab.service` and the Codex daemon's unit with
  `OOMPolicy=continue`: the bridge restarts, as at every rollout; the Codex daemon isn't
  restarted for it, and its running turns go on. A VM keeps its swap file as its first boot made
  it, 8 GiB on every VM launched before this release. **On your own machines, run `zab service
  install` again** once zab is upgraded: it writes the line, and a running Codex daemon takes it
  at the reload, without a restart (SPEC §13.3). Until then the units are as before.
- **No `!plans` round before an upgrade from this release on** (#989, below). `!upgrade-server`
  was already refused `busy:` while a plan applied, and now its plan names the plans in flight
  on every bot; `deploy.sh` waits for a plan applying or approved, or refuses: an upgrade from
  0.2.21 no longer starts with `!plans` to every bot. The upgrade to 0.2.21 still does, since
  0.2.20 plans it, and so does a downgrade to 0.2.20 or older: that release's server half has
  no check.
- **New VMs get an 80 GB root, from an image built with this release** (#998;
  `workshop/aws/README.md`, "The VMs"). `launch.py` gives 80 GB, not 200, and `build_ami.py`
  builds on 80 GB, since EC2 launches no volume smaller than the image's snapshot. An image
  built before, whose root is 100 GB, still launches, with 100 GB: `launch.py` says so. Build
  the next workshop's image with this release for 80 GB roots. Running VMs keep their volumes;
  a filling disk now grows by itself (ADMIN §3.4). The image is smaller too (#997, below):
  `workshop/ami/build.sh` (#997) and `build_ami.py` (#998, its 80 GB root snapshot) changed, so
  a new image needs a build; running VMs need none. The 5 GiB swap file is the launch's first
  boot's, so a VM this release launches from an older image gets it too.

**Changes since 0.2.20**

**The bridge, on the participants' VMs and your own machines**

- **An agent's job killed for memory no longer takes the bridge with it** (#997, PR #1006;
  SPEC §13.3).
  The agents' commands run in the bridge's unit (Claude's) and the Codex daemon's, and systemd
  stops a unit whenever the kernel's OOM killer kills one of its processes: a Magma or Sage job
  that ran the VM out of memory took the bridge and every Claude turn down with it, or the
  daemon and every Codex turn, until the unit's restart. Both units now set
  `OOMPolicy=continue`: the job alone ends, and its turn sees it killed. `zab service install`
  hands a running Codex daemon the new line at its reload, without a restart, as it does a new
  open-file limit.
- **A job stopped as it starts no longer runs on** (#1020, PR #1021; SPEC §7.14). A stop (a `!stop
  jobs`, say) that came in the millisecond or so while `zab job _exec` started the job, before the
  job's process existed, reached the wrapper alone, which takes no action on a stop's signal: the
  job then ran without ever getting its SIGTERM, until systemd killed it 15 s later. Such a stop now
  ends the job's process before its program runs. The end post doesn't change: the job was stopped.

**The admin server and its bots**

- **A workshop's image and gift step change in Zulip** (#1043, PRs #1046, #1048; ADMIN §2.10;
  NEW-WORKSHOP §6). `!set-workshop <ws> ami=newest|ami-… gifts_step="…"|none`, from a global
  admin in `#zab-admins`, changes those two keys of an existing workshop's entry, which took an
  SSH session before (BOOTSTRAP §6.5's steps 2 and 4). Its plan shows each line old and new and
  what it affects (an image: the VMs launched from now on; a gift step: "Start here" posted from
  now on), and checks the image as `!new-workshop` checks a region: `newest` is the region's
  newest image in the fleet's scope, picked by the same code, once, at the plan, and that image
  is the one the apply sets; a DryRun launch of the workshop's instance types from it must pass.
  One global admin approves it; the config helper writes the two lines alone, keeps
  `admin.toml.bak` and records each value old and new in its `changes.jsonl`, copied into the
  audit chain; then the bots restart. A key that changes nothing, any other key, a gift step with
  a mention or a backtick, and a message of more than one line are refused. `!show-workshop <ws>`
  shows the entry as the bots loaded it. Both are the server's bot's alone. The config helper,
  which root runs, is in the release's privileged diff.
- **`!rollout` starts the stopped VMs it needs, and stops them again** (#995, PRs #1026, #1027,
  #1028; ADMIN §3, action 4; ORGANIZERS §3.5). A rollout of a fleet with idle stop used to need
  `!start all` first, then an hour of idle stop for each VM it woke. Now `push_config.py
  --start-stopped 8`, which the bot always passes, starts a row's stopped VM when the apply gets to
  its row, at most 8 at a time, rolls it out, and stops it again at once, unless it was used since
  its start (a turn or a message taken in since then, or a background job or a login still open,
  read on the VM by `idle_stop.py --in-use`) or that can't be read: then it is left running, for
  its idle stop where that is on, and otherwise until `!stop`. After 3 VMs in a row whose use can't
  be read, it starts no more. A VM that was running stays running, and so does one the waker
  started first. The plan's status table has a `power` column (`start, then stop` or `left
  running`), and the result's table one with each VM's outcome (`started, stopped again`, …); a
  failed start fails its row alone. The rollout's deadline grows with its rows: 30 minutes, or a
  minute a row. **`!trust-fix` does the same** (`trust_fix.py --start-stopped 6`, six at a time):
  its dry run still reads a stopped VM `not reached`, and its apply starts it for its fix and stops
  it again, unless it was used since its start, its use can't be read, or its fix may still be
  running there (cut short, or apt-get killed mid-install); the commands printed under its table
  for a VM stopped again begin with `!start <slug>` (#1031, PR #1033). A VM left running on a fleet
  never rolled out has no idle stop, and stays up until `!stop`. Its deadline is now an hour, or
  2.5 minutes a row.
- **One rollout of every workshop, from `#zab-admins`** (#995, PR #1030; ADMIN §2.2). `!rollout
  VERSION every-workshop [the rollout's words]` and `!trust-fix every-workshop`, to the server's
  bot, from a global admin: one plan, whose part for each workshop with a VM is exactly that
  workshop's own `!rollout VERSION all …` (or `!trust-fix all`), with a status table each;
  approved once, with the phrase `rollout <n>` for the rollout. Its apply holds every workshop's
  lock, runs the parts in turn, each with its own records and result in the plan's topic, one that
  fails not stopping the next, then one line for them all. Once a part halts its starts (3 VMs in
  a row whose use can't be read), the later parts start no VM (#1031, PR #1033). A rollout or
  trust fix that halts so now ends `❌` (its script exits 3, or 4 with a row not done), even with
  every row done; after an exit 3, the rollout's status read still runs and its release is
  recorded. The ledger reads each part as that workshop's rollout of `all`, which `!adopt-spare`
  replays. `every-workshop` is reserved: no roster slug may be it.

- **`!launch` gives each VM an 80 GB root, not 200** (#998, PR #1004; `workshop/aws/README.md`,
  "The VMs"): the shared Mathlib is the default, where each topic once built its own (#205), and a
  filling disk grows by itself (below). `launch.py` takes an older image's own root where it
  is larger (100 GB before this release), which EC2 requires, and `build_ami.py` builds on
  80 GB. The cost estimate prices a volume whose size it hasn't read at 80 GB too (ADMIN
  §11.2); a read one, at its size, as before.
- **A new VM's disk is whole within minutes of its launch** (#1007, PR #1008;
  `workshop/aws/README.md`, "The VMs"; ORGANIZERS §3.2). A volume made from the image fetched each
  block from S3 on its first read, at about 5 MiB/s: on a VM whose first boot's warm-up hadn't read
  it yet, such as a spare handed over the day it was launched, the first `import Mathlib` took about
  half an hour (#999). `launch.py` now asks EBS to initialize each new root volume at 200 MiB/s
  (`--init-rate`, new: 0, or 100 to 300; 0 keeps EBS's default rate), spares included, and its
  output and summary name the rate. `!launch` takes the default. The cost estimate prices it once
  per volume, at AWS's list price per GB, on the volume's size: an upper bound, since EBS charges
  for the snapshot's data (ADMIN §11.2).
- **A participant's disk grows by itself** (#998, PRs #1002, #1003; ADMIN §3.4, ORGANIZERS
  §4.1). When a running
  VM's root file system is 85% used or more, by the collector's last read, the workshop's bot
  grows its volume by half, rounded up to whole GB, to at most 400 GB, then its partition and
  file system online, with `!grow-disk`'s script (`grow_disk.py --auto-cap 400`, new) and
  permissions: no plan, no restart, and its running turns go on. One line in the workshop's
  alerts channel (topic `disk`) says what grew, from what to what, and why, and a `disk_grow`
  audit record keeps it; a line Zulip never took is posted again at each look until it lands,
  without another resize. EBS's one change of a volume every 6 hours is kept: the next growth
  waits for the time the script names, and the line says so when the disk is still above 85%.
  A failure is said and tried again 30 minutes later, 3 tries in all; at 400 GB it says so
  once; either way nothing more is tried until the disk is below 85%. A stopped VM is never
  grown, nor started for it. A workshop without an `alerts_channel` gets no automatic growth.
  A growth holds its workshop as a plan's apply does: an approval meanwhile is answered
  `busy:`, unless it is a `!stop` or `!start` that doesn't name the VM growing; and a growth
  waits while a plan applies.
  `!grow-disk` stays for a step by hand, sooner, larger, or past 400 GB.
- **The collector sweeps every running VM** (#998, PR #1001; ADMIN §4.1). It read only VMs whose
  idle stop was off, every 10 minutes, so the console's values of every VM whose idle stop was on,
  every workshop VM in practice, its disk use among them, came from `!status` alone. Now every other
  running VM is read every 10 minutes too, as the read user alone (`status.py --read-user-only`),
  whose sessions idle stop doesn't count as logins; a VM that user can't read, whose idle stop
  predates #507, is left out of that read and keeps its last values. Each read names the instance it
  reached (`status.py`'s new `instance`), and the console no longer shows a row's old VM's values
  for a VM handed over to it since.

- **The waker's journal says why it started each VM** (#1017, PR #1019; SPEC §13.4, ADMIN
  §1.2). It
  logged nothing about its starts, so nobody could tell why a VM kept coming back. Each start
  request now has an INFO line after it, `Wake start:` with `result=ok` or the code of a
  refusal or a failure, and each wake given up before its request a `Wake not started:` line
  with the reason. The line names the workshop, the VM, the bot, the message's and its
  sender's IDs, never the text, and why the message counts: a DM, a mention or a channel
  message without one (`why`), the VM's state when the waker first saw it (`seen`: `running`
  for a message sent just before a stop, kept for the next poll), `live` or `catch-up` (`via`),
  and its age.

- **A Zulip outage no longer drops a wake** (#1022, PR #1023; SPEC §13.4.1). Just before a start
  request the waker checks the VM's owner once more, with Zulip, and any error there ended the
  wake: during a 502 outage a participant's DM to a stopped VM got no answer, and the VM stayed
  stopped until their next message. Now a 5xx, a 429, a response that isn't JSON, a timeout or a
  connection error is tried again, from the VM's state, after 5 s, then twice as long each time up
  to a minute, for five minutes; the last try comes at least 5 s before they end. An owner check
  Zulip hasn't answered by their end is cut off, and none begins that a 429's long `Retry-After`
  would hold past it. The messages keep waiting meanwhile, and those that arrive join them. The
  first failure logs `Wake delayed: … (Zulip unavailable: <kind>)`; a wake still without Zulip
  after five minutes logs `Wake not started:` with the same reason, and its messages are dropped,
  as before. A refusal, such as a deactivated bot's 401, still ends the wake at once, with no
  start.

**Deploying**

- **The deploy clone's fetch starts no git maintenance** (#1024, PR #1025; BOOTSTRAP §13.4, *Onto
  the public repository's commits*). Step 2 fetches the running release's tag and `C` from `~/zab`
  into a clone of the public repository, which brings the private history in as a second pack. From
  git 2.54 on, the maintenance that a fetch starts then goes on writing in the clone in the
  background, while you check it and deploy from it: a commit-graph of that history, and a repack
  when neither of the two packs holds twice as many objects as the other. The step's fetch now
  passes `-c maintenance.auto=false`, as `deploy.sh`'s fetch on the server does (#933).
- **The maintainer's release in one command: `upgrade.py --publish`** (#991, PRs #1035, #1037,
  #1038; BOOTSTRAP §13.4; the adminserver README). Run from the copy of the running release, it
  does all of this:
  - it reviews the release with that copy's `deploy.sh`, compares the review's SHA-256 with the
    release message's, and asks once before it signs;
  - it signs and verifies the private tag;
  - it exports the release with the release's own export tool, then commits and signs the
    public tag;
  - it pushes the public `main` and the tag together (`git push --atomic`), and the private tag
    last;
  - it ends with the `!upgrade-server` line to send.

  Every refusal comes before any push: the export's, a tag that doesn't verify, a public `main`
  that moved, a missing identity, or `gh`'s token without the `workflow` scope. A run that
  stopped goes on from where it stopped when the same command runs again. Without `--publish`,
  a deployer's run is unchanged. `--since vP` lets the new release's own copy finish a run once
  its tag verifies. That is how v0.2.21, the first release with `--publish`, is published.
- **A hand deploy checks for the plans in flight itself** (#989, PR #1034; ADMIN §2.4 step 6,
  BOOTSTRAP §13.4). An upgrade or a downgrade by `deploy.sh` restarts the bots, which interrupts
  every plan being planned, approved or applying: a deployer had to send `!plans` to every bot
  first, and watch for a progress message. Now its server half, once the release is built and before
  anything is installed, reads the bots' `state.db` read-only, as `zab-admin` (`python -m
  zab.admin.inflight`), and waits for any plan applying or approved, a month-end run included, up to
  `--plan-wait MINUTES` (15), then refuses, naming each plan with its bot: nothing is deployed. A
  plan pending or being planned is named and doesn't hold it: the restart interrupts one being
  planned, and a pending one, whose hash names the old release, is found stale at its approval.
  `--interrupt-plans REASON` goes on for a plan that is stuck, and the deploy record, which the bot
  copies into the audit log, keeps the reason and the plans cut (`unknown` when they couldn't be
  read). A deploy of a release without the check, 0.2.20 or older, a downgrade's target say, runs
  that release's server half, which has none: send `!plans` to every bot first, as before. This
  release's `deploy.sh` says so and refuses the two options for it; the target's own, as a rollback
  runs it, says nothing, and refuses them as unknown options.
- **`!upgrade-server` names the plans in flight** (#989, PR #1036; ADMIN §2.4 steps 5 and 6). Its
  plan's notes name the plans applying or approved on every bot, until each of which its approval is
  answered `busy:` and not recorded, and those pending or being planned, with what the bots' restart
  does to each. A `busy:` answer names the bot of the plan that holds the lock when it is another
  bot's: `busy: P-41 is applying on the server's bot` to an organizer while an upgrade or a plan of
  every workshop applies, and `… on <workshop>'s bot` to the upgrade's own approval.

**Workshop scripts**

- **A VM's first day takes up to about 5.6 GB less disk** (#997, PR #1006; `workshop/ami/README.md`,
  "The image's footprint"). The first boot makes a 5 GiB swap file instead of 8 GiB, which `df`
  counted as used, sized for SPEC §7.10's busiest moment, and leaves a VM's active one alone. The
  image leaves out conda's package cache (`conda clean -afy`) and apt's, before the smoke test, each
  saving in the build's log; Mathlib's downloaded archives (`~/.cache/mathlib`), in a step of their
  own; and package documentation, through a dpkg filter that keeps copyright files and Macaulay2's
  tree, from which its `help` databases are built. The filter stays on the image, so `texdoc` loses
  the manuals the TeX Live packages shipped, such as biblatex's (`texlive-bibtex-extra`'s 107 MB):
  use CTAN, or bring a package's back on a VM with `sudo rm /etc/dpkg/dpkg.cfg.d/zab-no-doc` and
  `sudo apt-get install --reinstall PACKAGE`. Both smoke tests run a new project's first `lake
  build` with no network, which must fetch nothing and run no Mathlib cache. The volume warm-up no
  longer reads the archives.

- **A failed SSH connect is tried again, to a VM that answered earlier in the run** (#1009,
  PR #1013; `workshop/admin/README.md`, "Either way"). An adoption of a spare failed when one of its
  connections, `push_config.py`'s staging directory, timed out at the TCP connect between
  calls that reached the VM. Now `push_config.py`, `final_sync.py`, `trust_fix.py` and
  `provision_repos.py` try such a connect twice more, 5 s and then 15 s later, which covers
  about 50 s; a call to a VM that stays dark then fails after up to about 65 s, not 15 s, and
  later calls to it at once. Only ssh's own connect failure is retried (exit 255, with
  `Connection timed out`, `Connection refused` or `No route to host` for the VM's address and
  nothing else), not a command whose connection was cut: no command of these scripts prints
  that line itself. A VM that hasn't answered in the run, stopped or at a wrong address,
  fails at its first try as before. The VM's row notes a retry that connected
  (`ssh: connected on try 2 (…)`), and a failed connect's line says when it began, UTC
  (`… Connection timed out (began 09:31:05Z)`).

**Docs**

- SPEC §7.10, §7.14 and §13.3 say that the kernel's OOM killer is weighted to take a background
  job first, not that it always does (#997): its `OOMScoreAdjust=500`, 300 above the agents'
  commands, adds 0.3 × (memory + swap) to its score, so a process that much larger goes first.
- DECISIONS' verification log has three rows from live runs (PR #1010): `!upgrade-server` from
  an anonymous HTTPS `release_repo`, in admin end-to-end A10 and A10b (#959); a new VM's first
  `import Mathlib` at EBS's default initialization rate and at 200 and 300 MiB/s (#1007); and
  what a VM's snapshot holds, and a restore's time, for block-level cold storage (#999).
- SPEC and ADMIN describe v0.2.21.

**Tests and CI**

- End-to-end parts that stop the test VM tolerate the test waker (#1017, PR #1019). Scenario 8's
  cold import timed out when the waker started the VM again 18 s after the part's stop, for an owner
  message it saw just before: the polls never read `stopped`. The new `TestEc2.wait_stopped` takes
  `pending`, or `running` after `stopping`, as the stop followed by such a start, and polls every 2
  s. Scenario 8's cold import and 18's job cut off by a stop take that start as their own, noted,
  and start the VM only if it is still stopped. Scenarios 10 and 11, which need the VM stopped for
  their wake, fail at once on such a start, pointing at the waker's `Wake start:` line, where they
  timed out after 5 or 10 minutes.
- A test that runs BOOTSTRAP §13.4's step 2 twice makes its second deploy clone in a fresh `HOME`,
  where it removed the first one (#1024, PR #1025). Under git 2.56, the background repack that the
  step's fetch started could refill the clone's `.git` as `shutil.rmtree` emptied it (`Directory not
  empty`). A new test traces the step: its fetch, and no `maintenance run`.
- **Admin end-to-end A26: a filling disk grows by itself, online** (#998, PR #1045; ADMIN §7),
  on the rig, after A21. `zab-test-b`'s disk is filled past 85% over SSH while a process writes
  to it every 2 s, and the workshop's bot grows its volume by half: its line in the alerts
  channel, EC2's modification, `df` below 85% after, one `disk_grow` audit record, no restart of
  the bridge or the VM, and the writer one process throughout. A second fill at once, within
  EBS's 6 hours, grows nothing and says nothing more.
- **Admin end-to-end, the other new parts** (ADMIN §7): A25, a stopped VM that `!rollout`
  starts, rolls out and stops again, beside a running one it leaves running (#995, PR #1027);
  A24 does the same for `!trust-fix` (#995, PR #1028); A10, a deploy refused after its build
  while a plan applies, naming the plan with its bot, the release directory gone and the plan
  ending `✅` (#989, PR #1034); and A27, `!set-workshop` and `!show-workshop` on the rig's
  second workshop: its refusals, `ami=newest` with a gift step, applied and read back, the
  helper's record and the audit chain's, then the gift step removed (#1043, PR #1048).
- **CI's pull-request run is shorter** (#988, PRs #1014, #1015, #1016; AGENTS.md §4.3, §4.4).
  The deploy rig's tests (marked `deploy_rig`) run once per pull request, under 3.12, the admin
  server's Python, in a job of their own, `rigs (3.12)`, and a push to `main` runs them under
  every version; each process bootstraps the rig once, and its releases carry stand-ins for
  the self-check's scripts, the real ones checked by a `shipped` rig. A test helper no longer
  reads a half-written line of a fake script's calls, and two fixed waits are shorter.
- The release tests' checkout is on `main` whatever the maintainer's `init.defaultBranch` (#1042,
  PR #1044): with `init.defaultBranch = main` in the global git config, seven tests of
  `tests/e2e/admin/test_harness_release.py` failed, and with them the offline suite that
  `tools/publish/export.py` runs, so the export refused.

**Known limits**

- **The collector's sweep at scale** (#998, PR #1001; ADMIN §4.1): one `status.py` run per
  workshop, 8 VMs at a time, one workshop after another, each cut off at 15 minutes. At about
  7 s a read, a workshop of about 1,000 running VMs outruns that and merges nothing, every
  cycle; its disk reads then come from `!status` alone, and nothing grows there by itself.
- **A VM the sweep doesn't read** (#998): beside a VM whose idle stop predates #507, a VM with
  no read user whose last read predates a change of its idle stop (after `!idle-stop 0`, or
  launched and not rolled out yet) is left out until a `!status` reads it.

## 0.2.20

What is new since 0.2.19: background jobs that outlive a turn, with a post and a report turn when
one ends, idle stop held off while one runs, and `!stop NAME` (#655); the admin server's first
in-band upgrade, `!upgrade-server`, which installs this release (#569); the VMs' trust fix as an
approved plan, `!trust-fix` (#992); `release_repo` by a public repository's HTTPS address, fetched
anonymously (#959); root's helpers without Unix sockets (#896); an answer to a `!new` where the
agent has a session already (#985); `deploy.sh --review`'s push chained behind `tag -v` (#968),
and its bundle fetch without git maintenance (#933); end-to-end timings that count the rig's own
Zulip outage (#943); and documentation. Each change cites its issue and then its pull request.

**Upgrade notes.**

- **This release is the first one deployed in-band** (#569; ADMIN §1.6, BOOTSTRAP §13.4), on a
  server that runs 0.2.19 with `release_repo` set, as 0.2.19's notes describe. Review it with
  0.2.19's own `deploy.sh --review <commit> --since v0.2.19`. Once its signed tag is in
  `release_repo` (for the public repository, once the release is published there), send
  `!upgrade-server v0.2.20 sha256=<the review's SHA-256>` to the global admin bot, and approve its
  plan, which takes one deployer. The server fetches and checks the release, builds its fleet
  wheel, installs it and restarts its units, and the bots restart themselves into it: nothing
  reaches the server over SSH. The deploy takes no new `admin.toml` key and changes no IAM policy
  (`render_policy.py` is unchanged). It changes two of the server's units, the config helper's and
  the plan helper's, which can no longer make a Unix socket (#896, below). The plan of this upgrade
  is 0.2.19's helper's: the plan helper's changes below show from the next upgrade on. A server
  that runs an older release, or 0.2.19 without `release_repo`, takes this release from
  `deploy.sh`, as before (BOOTSTRAP §13.4, *When `deploy.sh` is still the way*). The files host
  has nothing to deploy: what it runs, `workshop/files/` and `zab.workspace`, is unchanged.
- **`release_repo` may name a public repository by its HTTPS address,**
  `https://github.com/<OWNER>/<REPO>.git`, which `!upgrade-server` fetches anonymously, with no
  deploy key (#959, PR #976; BOOTSTRAP §13.4): for the public zab repository,
  `release_repo = "https://github.com/MathAgents/zulip-agent-bridge.git"`, once the server runs
  this release. The SSH form, `git@github.com:<OWNER>/<REPO>.git` with the deploy key, keeps
  working, and is the one for a private repository. Either way the tags are verified against
  `allowed_signers`. An earlier release's loader refuses the HTTPS form: before a downgrade to
  one, change the line back to the SSH form, or delete it (§13.4).
- **On a fleet launched from an image older than 0.2.19's, `!trust-fix all` before the rollout**
  (#992, PR #994; ORGANIZERS §4.4), in each workshop's organizers channel, once the admin server
  runs this release: it does what 0.2.19's notes had `workshop/admin/trust_fix.py` do in a shell
  on the server, as a plan an organizer approves, and changes nothing on a VM already fixed. A
  fleet that skipped 0.2.19's rollout gets 0.2.19's changes with this one, `restart-codex`
  included: read 0.2.19's upgrade notes for the VMs too.
- **Background jobs that outlive a turn** (#655; SPEC §7.14, D44; ORGANIZERS §4.1, §4.2). An
  agent asked for a long computation now runs it as a background job,
  `zab job start --name NAME -- COMMAND ARG…`, and ends its turn, so it answers other messages
  meanwhile. When an attached job (one started in a turn; SPEC §7.14) ends, the bot posts in the
  topic, mentioning the person who asked, and starts a turn for the agent to report the result
  (`--no-report` leaves only the post). For organizers:

  - **Idle stop:** a running job holds its VM up, whatever its load, for at most its cap, 12 hours
    (`[jobs] max_hours`). From the end of the last turn a person's message started, report turns
    that start further jobs can hold a VM for at most about 4 × the cap, 48 VM-hours with the
    default, plus the time the turns themselves run, which isn't capped. Idle stop counts a job
    only within its own cap plus 15 minutes (#924).
  - **Limits, per VM:** at most 4 jobs at once, and 75% of the memory for all of them together, with
    no swap (`zab-jobs.slice`); no limit per topic. A job can't start another.
  - **Stopping:** `!stop` stops the turn only, and names the jobs that keep running; `!stop NAME`
    and `!stop jobs` stop jobs. A VM stop (`!stop alice`, `!retire`, a reboot) cuts jobs off, and
    nothing restarts them: when the VM next starts, the topic says "was cut off when the VM
    stopped".
  - **Inside a job:** no `sudo` (`NoNewPrivileges`) and no input (`/dev/null`), which the agents'
    instructions say, and a log of at most 1 GiB.
  - **The rollout:** `!rollout vX.Y.Z all restart-codex`, rerun for a VM whose Codex turns kept its
    daemon, as for 0.2.19 (#830). The rollout's `zab service install` writes the slice and its
    idle-stop step brings the script with the job rule (#924), with no other step. `restart-codex`
    matters for the jobs, which find their topic by `ZAB_SESSION` (§5.6), set since 0.2.19: a
    Codex thread a daemon loaded under a bridge older than 0.2.19 runs without it, and one
    reopened for another session keeps the old value, until the daemon restarts. A job its agent
    starts then is unattached, with no end post and no report turn.
- **On your own machines, run `zab service install` again** once zab is upgraded (#655, PR #930):
  it writes `zab-jobs.slice`, the jobs' limits. Until then `zab job start` refuses, with
  `background jobs are off here: zab-jobs.slice isn't installed with its memory limits`, rather
  than run a job without them. A workshop VM gets the slice at its rollout (above).

**Changes since 0.2.19**

**The bridge, on the participants' VMs and your own machines**

- **Background jobs that outlive a turn** (#655, PRs #923, #928, #932, #940, #934, #941, #942; SPEC
  §7.14, Appendix A.3). `zab job start --name NAME [--no-report] -- COMMAND ARG…` runs a command
  as a transient systemd unit of the bridge's user (`agent` on the workshop VMs), in
  `zab-jobs.slice`, with its output in a log and its own cap; `zab job list`, `status`, `log` and
  `stop` see the jobs of the turn's session (`list --all`: the machine's). The bridge watches the
  machine's jobs: when an attached one ends (started in a turn; SPEC §7.14), the topic's bot posts
  its end, mentioning the person who asked, and starts a turn for the agent to report, at most 3 in
  a row with no message from a person between; a job cut off by a VM stop is a note for the next
  turn a person's message starts. Topic `!status` and the sentinel's `!vm` list the running jobs;
  `!stop NAME` and `!stop jobs` stop them, and `!stop` stops the turn only, naming the jobs that run
  on.
- **The background jobs' slice and limits** (#655, PR #930; SPEC §5.2, §13.3).
  `zab service install` writes `zab-jobs.slice`: all background jobs together get at most
  `[jobs] max_memory_percent` of the memory (75 by default) and no swap. `[jobs]` also takes
  `report`, `max_running` (4 per machine) and `max_hours` (12 per job). `uninstall` stops the slice
  last, and every job in it. **Before rolling a VM back below this release,** run
  `systemctl --user stop zab-jobs.slice` as `agent`: an older release's `uninstall` doesn't know the
  slice, and leaves its jobs running.
- **The agents run long work as background jobs** (#655, PR #926; the agents' instructions,
  *Long-running commands*; SPEC §7.14). Up to about 50 seconds a command still runs in the
  foreground, and a command of a few minutes whose result the participant waits for still runs in
  the turn, checked every 30 to 50 seconds with a note after each check. Anything longer, or
  anything the participant needn't wait for, now goes to
  `zab job start --name NAME -- COMMAND ARG…`: the agent says what runs, for roughly how long, and
  that zab will post when it ends and start a turn for it to report, then ends its turn;
  `--no-report` leaves only the post. The text names `zab job status`, `log`, `list` and `stop`,
  says that the participant's `!stop` stops the turn and `!stop NAME` the job, asks for results and
  checkpoints in files, since a VM stop cuts a job off and nothing restarts it, and gives the VM's
  limits (4 jobs at once, 12 hours each, 75% of the memory together) and that a report turn uses the
  plan. It also says that a job can't use `sudo`, that a job gets exactly one SIGTERM when it is
  stopped, at its time limit or at a VM shutdown, and SIGKILL 15 seconds later (about 5 seconds
  later at a VM shutdown), so that a long job saves its progress within a few seconds of SIGTERM,
  what to say when `zab job start` reports the job unattached or fails, and how zab's report prompt
  and its waiting notes are marked (`[zab: a background job ended]`, `[zab: background jobs]`). It
  no longer says that a command started in a turn ends with it: Claude Code stops its background
  commands, a Codex command may run on, and nothing reports either's end. `nohup`, `setsid` and `&`
  are never for work that should outlive the turn. Claude is told never to use `ScheduleWakeup` or
  `CronCreate`, which don't work under `-p`, since the CLI has exited by then, and never to wait
  with `Monitor`: under `-p` it keeps the turn open until its event, however long (#655's VERIFY
  V4). Both agents get the same text, at their VM's next `!rollout`.
- **`!new` where the agent already has a session in the topic gets an answer** (#985, PR #986;
  SPEC §4.6). `@codex !new`, with or without options or a prompt, where Codex already has a session
  in the topic, answered "Unknown command; use !help.", and its prompt was dropped without a
  word. Now Codex answers that the topic already has a Codex session, and that a new one takes
  a new topic, or `!detach` first; with a prompt, also that the prompt wasn't sent to Codex, and
  that sent again without `!new` it continues the session. The same holds for Claude, and for a
  `!new` without a mention that reaches that agent alone (under `!unmentioned last`, the topic's
  last mention naming it). One without a mention that reaches both agents still gets no answer
  from an agent with a session here, while one without a session starts its own.
- **Closing the Codex backend in spawn mode ends its app-server** (#967, PR #971; SPEC §8.1,
  §8.2). With `connect = "spawn"`, where the bridge runs its own `codex app-server` child, a close
  that came while a failed connection still waited for its reader stopped, since #965, before
  the child's `terminate()`, and the child ran on. The child now gets its SIGTERM before that
  wait. On a close that isn't cancelled, the wait for its exit and a `kill()` after 5 s follow, as
  before; on one that is, nothing follows the SIGTERM. The default, `connect = "daemon"`, which
  the workshop VMs run, is unchanged.

**The admin server and its bots**

- **`!trust-fix SEL`: the VMs' trust fix as a plan, with no shell on the server** (#992, PR #994;
  ADMIN §2.2, §2.4, §3; ORGANIZERS §4.4). On a fleet from an older image,
  `workshop/admin/trust_fix.py` (its README's §10) ran in a shell on the admin server, over SSH
  opened for it. Now an organizer sends `!trust-fix all`, or slugs, in the workshop's organizers
  channel, before the release's rollout. Its plan is the script's dry run, one row per VM, then
  the status table; its approval applies it, as the bots' own user with the fleet key and pinned
  host keys that `!rollout` uses; its result is the script's table, each row's outcome. A stopped
  VM is shown `not reached`, never started, and fails the apply, whose last lines name the
  `!trust-fix` to send for the rows not done. One approver, no phrase; `all` is the rows with a
  VM; 60 minutes at most, or 2 minutes a row above 30. Each VM's outcome is printed as it ends (the
  progress message shows the latest), so a timeout keeps the VMs done (ORGANIZERS §4.4 says what
  to send then). It is refused at its request while a `!rollout` or `!final-sync` of the workshop
  is approved or applying, and they while it is: they share each VM's idle-stop hold. The bot
  runs the script with its new `--admin-bot`, whose dry run exits 0 once the table is printed,
  and whose printed reruns are `!trust-fix <slugs>`; its commands for a deployer start
  `sudo -u zab-admin`.
- **`release_repo` takes a public repository's HTTPS form** (#959, PR #976; ADMIN §1.6,
  BOOTSTRAP §13.4). `admin.toml`'s loader takes `https://github.com/` and the repository alone:
  no user, token, port or other host. A refused `release_repo` is never shown, since it could
  hold a credential. The plan helper fetches that form over HTTPS with no credential helper,
  prompt or redirect, and its unit needs no new access.
- **`!upgrade-server`'s plan shows an encoded surrogate as `deploy.sh`'s review does** (#963,
  PR #973; ADMIN §1.6). The plan helper reads back the review the server's `deploy.sh` wrote
  through its `sanitize`, through `sanitized()`, which now decodes a line with `surrogatepass`,
  as perl's lax `utf8::decode` does: an encoded surrogate (`ED A0 80`) shows as `<U+D800>` on both
  sides, where the helper showed each high byte of its line as `<XX>`. A10b now compares the two
  byte for byte (below).
- **Root's helpers can make no Unix socket** (#896, PR #982; ADMIN §1.2). A read-only mount stops
  neither a `connect()` nor a `sendto()` on a socket. So as root, the config helper and the
  upgrade's plan helper could reach PID 1's private socket, the system bus and the starter's
  socket from their sandboxes through `socket(AF_UNIX)`, and any datagram socket on the host
  (journald's, chronyd's where chrony runs) from a `socketpair()`'s datagram end. Now the config
  helper may call `socket()` for no family (`RestrictAddressFamilies=none`) and the plan helper
  for `AF_INET` and `AF_INET6` alone; neither may call `socketpair()`
  (`SystemCallFilter=~socketpair:EPERM`) or use io_uring, whose operations make sockets past
  `RestrictAddressFamilies` (`SystemCallFilter=~@aio:EPERM`). Each helper's own run is tested
  under its unit's settings.

**Deploying**

- **The self-check runs the upgrade helpers' commands too** (#896, PR #982; ADMIN §1.6). Before the
  switch, `selfcheck` ran the config helper's command, as its unit gives it, with `--help`; it
  now runs the plan helper's and the apply helper's as well, asking each for its help inside
  the call, which names the action. So a release whose `upgradehelper` imports from the venv,
  or whose unit calls the wrong action, fails before it becomes current, not at the next
  `!upgrade-server`.
- **`deploy.sh --review` prints the tag's push chained behind `tag -v`** (#968, PR #972;
  BOOTSTRAP §9). Its last lines are now `Sign it once reviewed, then verify it:`, with the
  `tag -s` and `tag -v` lines, then `Only after the Good line, push it, chained behind tag -v
  again:`, with `git -C … tag -v vX.Y.Z >/dev/null 2>&1 && git -C … push origin vX.Y.Z`. git
  2.43's `tag -s` makes an unsigned tag and exits 0 when it can't sign, as when the agent no
  longer holds the key, so the three lines pasted at once could push an unsigned tag; now they
  push nothing unless the tag verifies.
- **`upgrade.py` says that it publishes nothing** (#960, PR #974; the adminserver README,
  BOOTSTRAP §13.4). `!upgrade-server` fetches the release's tags from `release_repo`; with the
  public repository, those are the tags of the release's publication there, which its maintainer
  signs and pushes before the upgrade. `upgrade.py` signs the tag in your clone and pushes it to
  that clone's origin at most, so it never makes them, and won't: 0.2.19's note said "yet". Its
  docstring and the adminserver README say so, and its last lines no longer point to a deploy
  with `deploy.sh` from its copy: they say that nothing is published, and point to BOOTSTRAP
  §13.4. BOOTSTRAP §13.4 says the same, and that the plan refuses (`the fetch of … failed`)
  until the new release's public tag is there.
- **`deploy.sh`'s bundle fetch starts no git maintenance** (#933, PR #984; ADMIN §1.6). On the
  server, `deploy.sh` fetches the release's bundle into a temporary repository that it removes at
  exit. From git 2.47 on, the maintenance a fetch starts runs in the background, and from 2.54 on,
  with a long history, it writes a commit-graph, which could still be under way there as the
  repository is removed. The fetch now passes
  `-c maintenance.auto=false` on its own command line, writing no config. The server's git
  (2.43) runs that maintenance in the foreground, where it can't race the removal; it now
  skips it too.

**Workshop scripts**

- **Idle stop keeps a VM with a running background job up** (#655, PR #924; SPEC §7.14,
  `workshop/admin/README.md` §8). While one of `agent`'s `zab-job-*` units (`zab job start`'s
  transient units) is active, the VM stays up whatever its load, so a job that sleeps or waits on
  the network or the disk isn't powered off under it. The verdict says
  `stay up: 1 background job running`. Each job's own cap, `[jobs] max_hours` (12 hours by default),
  stops it, and the timeout counts again once it has ended. No hold outlasts a cap: a unit holds
  only while it has been active for less than its own cap (`RuntimeMaxUSec`) and 15 minutes, and one
  without a cap (made by hand) never does; a `systemctl` that can't list the units holds the VM up
  (`background jobs unknown`) only until that has lasted the bridge's `[jobs] max_hours` (12 by
  default) and 15 minutes in a row. The verdict says what it ignores. A power-off's verdict now
  reads `(no turn, no job, no login, …)`. **Every VM whose idle stop is on gets the rule at its
  next `!rollout`, its minutes kept:** a rollout without `idle-stop=`
  (`push_config.py --idle-stop-default`) now replaces a running timer's `idle_stop.py` with the
  release's, and leaves its units as they are, where it left the old script, which would power the
  VM off under a job whose load is under 0.5. Only `idle-stop=N` and `!idle-stop N` change the
  minutes, or turn idle stop on or off. A spare gets the rule at its next `!start`.

**Docs**

- SPEC §4.5 now describes `!unmentioned last` as it has worked since 0.2.19 (#955, PR #981): a
  `!new` that names an agent counts as a prompt to it, with or without a prompt of its own, so
  after a bare `@codex !new` the messages without a mention go to Codex. The SPEC counted only
  `!new <prompt>`; 0.2.19's notes described the behavior. ORGANIZERS §3.8 and the quick-start
  say so too. Nothing changes on the VMs.
- SPEC and ADMIN describe v0.2.20.

**Tests and CI**

- **End-to-end scenario 18, background jobs** (#655, PRs #935, #938), in the fast group. For each
  agent, a job started with `zab job start` outlives its turn: the turn ends at once, `!status` and
  `!vm` list the job, a message meanwhile gets a turn of its own, and the end post, with its
  `(job <id>)` tag, and the report turn follow. It also checks a job ending during a turn (steered
  in), `!stop` against `!stop NAME` (a `setsid` child included), a job across a bridge and a Codex
  daemon restart (its end posted once), the VM's limits (a fifth job refused, a job past the memory
  share killed, the bridge untouched) and, with the slow group, a job cut off by a VM stop. Scenario
  11's part 2: a sleeping job holds the VM up past idle stop's timeout, and the VM stops one idle
  timeout after it ends. Each part skips on a build that lacks what it tests. In every scenario, a
  429 refusal or a rig failure after a part missed a bound, in its first run or its rerun, now fails
  the part, the timing kept, where it used to run the part again, or skip it, and drop the timing.
- An end-to-end wait that succeeds after its calls to Zulip failed and were retried
  (connection errors, 429s) reports that time beside its own (#943, PR #983). A timing that ends
  at its result keeps the run of failures just before it, in which the rig couldn't look. The
  report shows the timing with those seconds; a hard bound missed only within them is undecided,
  no FAIL but no result, and one missed before them still fails. In a scenario that
  `run.py --require` names, an undecided bound leaves the scenario not passed, as a skipped part
  does. An undecided bound before a 429 or a rig failure is no miss: the part runs again, as
  after a bound met.
- `run.py --scenarios` with a scenario's number, or a range, runs every part of it, its `slow`
  parts too, such as 8's cold import and 18's VM stop (#978, PR #979), so that `--require` with
  the same numbers can pass. `fast` still runs none of those parts, and `slow` and `all` select
  as before.
- Admin end-to-end A10b's good release candidate carries a review with non-ASCII text and hidden
  characters (C0 and C1 controls, format characters, line and paragraph separators, non-ASCII
  spaces, default-ignorable and private-use code points, encoded surrogates, a line that isn't
  UTF-8), in a privileged file and as its CHANGELOG section (#963, PR #973; ADMIN §7). The plan's
  review, as the server shows it, must be the deployer's `.review` byte for byte, and its
  CHANGELOG section the server's perl's `sanitize` of the same bytes.
- A10b plans and applies its good release candidate over `release_repo`'s HTTPS form, from a
  public test repository that `ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO` names
  (`MathAgents/zab-test-release-*`), with the server's deploy key set aside, its refusals still
  over SSH (#959, PR #977; ADMIN §7). That repository gets only the run's exports of the commit
  under test, each tree first checked as `tools/publish` checks a release's. Unset, A10b runs
  over SSH alone, as before.

**Known limits**

- **Background jobs, not yet** (#655; SPEC §7.14, *Not yet*; PR #936): the sentinel's `!vm`, which
  answers a DM on the workshop VMs, lists the running jobs with their start and memory but without
  their topics, which a topic's `!status` gives; `status.py`, and so the admin bot's `!status` and
  the console, has no jobs column; `!final-sync` and `!retire` don't report running jobs, which
  `!retire` then cuts off; a workshop's cap can't be set from `admin.toml` yet.
- **A code point above U+10FFFF in a review** (#963, #975; DECISIONS, verification log,
  2026-11-08), which perl's lax `utf8::decode` accepts: `deploy.sh`'s `sanitize` writes it back
  raw, and `!upgrade-server`'s plan shows its line's bytes as `<XX>`. Both stay visible, but the
  plan's review then differs from the deployer's `.review` on that line.

## 0.2.19 — 2026-11-07

What is new since 0.2.18: the admin server's in-band upgrade, `!upgrade-server`, for the releases
after this one (#569), and `upgrade.py`, which reviews, signs, verifies and pushes a release on the
deployer's machine (#772); the automated month-end of the kept VMs (#570, #883); `!unmentioned
last` (#878); answers at once after a Zulip outage (#964); 10 turns of each agent at once on the
workshop VMs (#919), and their `apt-get update` repaired by the rollout and the trust fix (#947);
releases from the public repository (#958); Codex sessions reopened without loading their threads
(#632); sub-agents across a turn's end and `!stop` (#660, #847, #858), and the agents' notes while
one works (#668); a Codex identity record that vouches only within its app-server's run (#830);
trust stores without emSign ECC Root CA - G3, with a fix for VMs launched from an older image, and
Claude Code on the system store (#671, #816, #882); the edit bounds kept across restarts (#757,
#806); redaction and regular-expression memory (#666, #821, #833, #836); each `!retire` step on the
audit log as it ends (#837, #855); the export check's hard links and ambiguous archive headers
(#819, #888); two options of `deploy.sh` and a base signed by a retired key (#772, #587); the
workshop scripts' required scope and region (#808); images built from pinned releases of
Macaulay2's packages and PARI's data (#945); and documentation. Each change cites its issue and
then its pull request.

**Upgrade notes.**

- **This release is the last one deployed by hand** with `deploy.sh` from a deployer's machine,
  as before (#569). Its deploy installs and starts `!upgrade-server`'s two root helpers' path
  units (`zab-admin-upgrade-plan.path`, `zab-admin-upgrade.path`) and their state directory
  (`/var/lib/zab-admin-upgrade`); `admin.toml` needs no new key for the deploy. Then, once, over
  SSH (BOOTSTRAP §13.4): make the server's deploy key, add its public half to the release
  repository as a read-only deploy key, and set `release_repo` in `admin.toml`, on the server and
  in your copy, only after this release is deployed, since 0.2.18's loader refuses the key.
  Until then `!upgrade-server` is refused. From the next release on, a deployer reviews with
  the running release's `deploy.sh --review`, and sends
  `!upgrade-server vX.Y.Z sha256=<the review's SHA-256>` to the global admin bot once the
  release's signed tag is in `release_repo`. For the public repository's owner, `release_repo`
  is that repository, `MathAgents/zulip-agent-bridge`, whose published tags the server fetches
  (#958). The running release's tag there must name the commit the server's `deploys.jsonl`
  records, so a server running a release deployed from another repository's commit first takes
  one hand deploy of a published release: BOOTSTRAP §13.4, *Onto the public repository's
  commits*, with a check that ties the published commit to the one reviewed. For anyone else,
  `release_repo` is a private repository of their own holding the release tags (§13.4 makes
  it). BOOTSTRAP §13.4 also gives the commands for what still needs `deploy.sh`.
- **Roll the release out with `restart-codex`:** `!rollout vX.Y.Z all restart-codex`, or
  `workshop/admin/push_config.py … --restart-codex` (#830). A VM where a Codex turn was running
  keeps its daemon, and its row's note says `codex daemon NOT restarted: N Codex turn(s) running;
  rerun with --restart-codex when idle`: send the same line with that VM's slug in place of `all`,
  a minute or more after its Codex turns have ended. That rerun may report the same note, since
  the bridge's store counts such a turn as running until its topic reopens: the daemon's restart
  is then no longer needed. Two other notes, `codex daemon NOT restarted: zab status unreadable;
  rerun later` and `codex daemon NOT restarted: the bridge didn't stop (…)`, and `codex daemon
  restart failed: …`, call for the same rerun, a few minutes later. Without the restart, each
  Codex topic the old bridge had loaded holds its next message under "This session needs
  recovery; use !status to retry."
  until the app-server unloads its thread, a minute after the old bridge stopped, or after the
  topic's turn ended if one was running then; a `!status` there, or the bridge's next restart,
  then reopens it. Claude topics are not affected. The rollout also writes
  `max_concurrent_turns = 10` (#919), and repairs `apt-get update` on VMs from the Oct 19
  image (#947): their rows note `apt: removed …; held …`. A row's `apt: kept …` names a VM whose
  Macaulay2 source the rollout left alone, since it names other sources too, isn't a regular
  file, or is too large to be a sources file: look at that file and fix it by hand (`workshop/admin/README.md` §2.2).
- **The admin server.** Before deploying, check that workshops sharing a `refserve_url` share
  their `github_org`: the loader now refuses a file where they don't (#771), and the deploy's
  self-check stops there. The first deploy of this release replaces the server's uv with 0.13.7
  (#816). The deployer's machine needs `python3` 3.12 or newer (#781).
- **Trust stores** (#671, #816, #882). The admin server's venv gets certifi 2026.10.23 at its
  deploy. A rollout installs the bridge with the newest certifi, unhashed, through the VM's own
  uv. A VM launched from an image built before this release keeps the certifi of its other
  environments, which holds the root, and, on an image built before 2026-10-20, a uv older than
  0.13.4, which holds it too: `workshop/admin/trust_fix.py` (its README's §10) fixes them, and
  sets `CLAUDE_CODE_CERT_STORE=system` in Claude Code's managed settings (#882), a dry run
  first, then `--apply`, once per workshop. Run it after the admin server's deploy and before
  the rollout, so that the rollout's install goes through the fixed uv. On a VM of the Oct 19
  image whose `ca-certificates` is older, it first repairs that image's expired apt source, which
  would fail its `apt-get update` (#947). Each machine's system
  store needs `ca-certificates` 20260816ubuntu0.24.04.1 or newer, which unattended upgrades
  install. A waker installed by `workshop/admin/push_waker.py` gets certifi 2026.10.23 or newer
  at its next `--apply`. An image built with this release's `build.sh` holds none of these.
- **The audit log** (#837, #855): each step of a `!retire`'s row, and of a month-end run's, is a
  `retire_step` record, written as the step ends. A tool of your own that reads `audit.jsonl`
  sees two new events: `retire_step`, and `month_end` for the schedule's own events (#570; ADMIN
  §2.8).
- **Codex sessions reopen lazily** (#632): after the upgrade, and after each boot or wake, a Codex
  topic's thread loads at that topic's next message. Nothing to do.
- **Hand runs of the workshop scripts** need `--tag` (the workshop's scope) and, where they take
  one, `--region`; `build_ami.py` needs `--name` to build (#808). The admin bot passes them
  already.

**Changes since 0.2.18**

**The bridge, on the participants' VMs and your own machines**

- **After a Zulip outage longer than ten minutes, the answers come at once** (#964, PR #965;
  SPEC §7.8.2, §4.4). Zulip drops an event queue nobody polled for about ten minutes. The
  bridge's recovery used to confirm every session's card and reconcile every recent topic before
  anything else: a request or two per session against the bot's 150 a minute. Only then did it
  retry the answers Zulip had refused and read the messages sent meanwhile. Now it confirms only
  the cards of sessions with work in flight, then catches up the gap, retries the answers, and
  leaves the rest to the background housekeeping, as start-up has done since #443. On the test
  VM, end-to-end scenario 4's answer after the block had grown with the sessions, from 3 s on
  Oct 19 to 547 s on Nov 6, and missed its 600 s bound twice at v0.2.19's candidate; with the
  fix it came 6.3 s after the block. A follow-up for the Codex backend's shutdown in spawn mode
  is #967.
- **`!unmentioned last`: a message without a mention can stay with the last agent named** (#878,
  PRs #879, #881, #897; SPEC §4.5, "The rule `last`"; §4.6). A participant sends `!unmentioned
  last` to either bot in a direct message, and a message that names no bot then goes to the
  agent or agents that the topic's last prompt with a mention named, completed or typed, and to
  both where none has been named yet, or where none of those can take it; a command with a
  mention, such as `@codex !usage`, changes nothing, except `!new`, with or without a prompt,
  which records the agents it names as a prompt does, and a `!detach`, which takes the agents
  it detaches out of the record. `!unmentioned all`, the default, is #713's rule. One setting
  for all of the VM's agents, in every channel, kept across a restart, a stop and a wake;
  `bridge.unmentioned` in `config.toml` gives the default. An unmentioned `!stop` under `last`
  stops the named agents' turns only. The topic's record of who was named follows a moved
  session card, and a `!fork` starts its topic's record with the agents that forked, so a
  follow-up there stays with them. `!unmentioned` alone says which rule is in force, a DM
  `!status` shows it, and a topic's `!session` says where a message without a mention goes
  there. Multi-party channels and `bridge.multi_party=false` keep their rules; with the latter,
  `!unmentioned` says that the setting has no effect. The waker is unchanged: under `last` both
  bots still react ⏰ to an unmentioned message that wakes a VM, and the agent the record leaves
  out then stays silent. The old per-bot record (`topic_addressing:…`, unread since #713) is not
  used: the new one is the VM's, `topic_addressees:<stream>:<topic>`, written under both rules.
- **One answer to `!help`, `!vm` or `!tools` without a mention next to a `!detach`** (#899, PR
  #909; SPEC §4.6). They came from both agents, or from neither, when a `!detach` of one agent
  came just after them, or just before them, and one bot read both messages before the other, as
  at a wake. Now the first by name of the agents that the channel and their allowlists let them
  reach answers (under `!unmentioned last`, of those the topic's last mention named), whatever
  the agents' sessions in the topic, a `!detach` there or their sign-ins: an agent that waits
  for a mention after `!detach` still answers them. A topic's `!unmentioned` too. Who gets a
  message without a mention is unchanged. `!stop` with no turn running, and "No session here",
  still depend on the topic's sessions, and can still come from both agents, or from neither,
  next to a `!detach`.
- **Workshop VMs run 10 turns of each agent at once, not 4** (#919, PR #921; SPEC §7.10,
  ORGANIZERS §4.1): an agent's eleventh turn waits with ⏳, where its fifth did. It takes effect
  at the next `!rollout`, which writes `max_concurrent_turns = 10`. The schema's default (3), which
  `zab init`'s default profile leaves in force, and `zab init --profile workshop`'s 2 are
  unchanged.
- **The agents note progress while a sub-agent works** (#668, PR #922; the agents' instructions,
  *Sub-agents*). While a background sub-agent runs, the instructions tell each agent to keep
  reading the sub-agent's log every 30 to 50 seconds until it is done, and to write a one-line
  note right after each check's result, before the next check, never two checks in a row
  without one: how long it has run and what its log shows. The rule is the instructions', not
  the bridge's (0.2.11's *Known limits*). Claude Code's message on starting a background sub-agent
  says to report nothing of its results before it finishes, and with v0.2.11's text Claude
  sometimes chained log checks with no note between them, up to 130 seconds without one
  (0.2.11's *Known limits*). The instructions now say that this warning is about the
  sub-agent's findings, not its progress: the notes are still due, a status question still
  gets an answer from the log, and only a guess at what it will find is left out. Codex gets
  the same text. The VMs get it at their next `!rollout`.
  - *Measured for Claude on the test VM*, in one run; Codex wasn't measured with this text
    (end-to-end scenario 17's new part: three topics at once, each
    with Claude waiting on a background sub-agent doing thinking work, from the session
    transcripts; DECISIONS, verification log, 2026-11-07): with this text, the longest gaps
    between notes were 42.8, 43.2 and 42.1 seconds, with no two checks in a row without a note.
    Before the sentence "Write the note right after each check's result, before the next
    check" was added, they were 43, 88 and 127 seconds, two of the three topics running two or
    three checks back to back. The participant sees the notes in the status message, whose
    notes are refreshed about every 5 minutes (#754).
  - The new part requires every gap to be at most 65 seconds, a target rather than a bound in
    a release candidate's run (`run.py --require rc`).
- **Each agent's tool processes get `ZAB_SESSION`** (#655, PR #927): the zab session's id, next
  to `ZAB_BOT` (SPEC §5.6), for the background jobs #655 will record; nothing reads it yet, and
  like `ZAB_BOT` it grants nothing. A contract change, backward compatible: `SessionSpec.session`,
  empty by default, which unsets an inherited one.

- **A Codex identity record vouches only within its app-server's run** (#830, PR #854; SPEC §5.5,
  §7.3, §8.6, §8.7). The record of the git identity the bridge applied to a Codex thread now
  names the app-server's run: the boot, the process and its start time. After a boot, or a
  restart of the daemon alone, a thread that a terminal's client loaded before the bridge reopened
  it is refused rather than trusted on the earlier run's record, as is `!attach` of a detached
  session whose thread another client loaded since. A session in error whose turn is still running
  answers a message with "⚠️ **Bridge** (not Codex): This session needs recovery; use !status to
  retry.", not with ⏳ alone.
- **Codex sessions reopen without loading their threads** (#632, PR #818; SPEC §5.5, §7.8.1,
  §8.6). At its start the bridge resumes only the threads the app-server holds loaded; the others
  open from a snapshot of their turns and load at their first turn, `!fork`, `!btw`, `!model` or
  `!effort`. On a test VM after a boot, the `lean-lsp-mcp` processes went from 491 (25.9 GB) to
  none, and memory used from 30.5 GB to under 1 GB.
- **Sub-agents across a turn's end** (#660).
  - **Claude** (PR #814; SPEC §9.6, §9.7): while a background sub-agent runs, the bridge keeps
    Claude's input open after a result, so a message sent then gets ↪️ and a loop of its own,
    not ⏳ until the sub-agent ends; it closes at the latest 10 minutes after the last result. A
    turn `!stop`ped after one of its results ends ⏹, interrupted, not completed.
  - **Codex, a turn that ends with a sub-agent running** (PR #822; SPEC §8.5) says so: "⚠️
    **Bridge** (not Codex): A sub-agent was still running when this turn ended. Its answer won't
    be posted here: ask Codex about it in a new message, or send !stop to stop it."
  - **`!stop` stops a Codex thread's sub-agents** (PR #825; SPEC §8.4), at any depth up to 8,
    then the thread's own turn. A sub-agent attached as a session of its own in another topic is
    left to that topic's `!stop`.
  - **`!stop` with no turn running** (#847, PR #851; SPEC §4.6, §7.7, §9.6) no longer answers
    "Unknown command": Codex stops the sub-agents that ended turns left running ("No turn is
    running; stopped N sub-agent(s) that an earlier turn left running."), and both agents say
    when nothing runs. A contract change: `Capabilities.stop_subagents`, `Backend.stop_subagents`.
  - **Codex's sub-agents are found among the daemon's loaded threads** (#858, PR #861; SPEC
    §7.7), since `thread/list` lists none on Codex 0.157.1: so a `!stop` finds one left running
    across a bridge restart. The bridge logs each look at the loaded threads as
    `subagent_loaded`.
- **Each message's edit count and last edit are kept across restarts** (#757, PR #795; SPEC §4.9,
  §6.2), in `zab.db`, so a bridge that restarts again and again can't refresh a status message
  every few seconds.
- **A repeated summary waits for its gap, and `zab.service` restarts back off** (#806, PR #813;
  SPEC §4.9, §6.2, §13.3). A summary goes at once only the first time for its message; a repeat,
  as at each start of a bridge that crashes delivering it, waits the 60 s gap. The unit restarts
  after 5 s, then longer, up to 120 s, with no start limit; meanwhile `!vm` says "bridge
  starting", and `!restart` starts it at once. A rollout's `zab service install` installs the
  unit; on your own machine, run `zab service install` again.
- **Redaction** (#666, PR #801; #821, PR #828; SPEC §11.6). A key's match runs to the end of its
  token, so two keys glued together are one placeholder; a JWT glued behind a key takes every
  dot-joined segment after it; Claude's error, sign-in and title texts are stripped before they
  are redacted.
- **Bounded memory in regular expressions** (#833, PR #834; #836, PR #857): the patterns for math,
  code spans, the console's sentinel, regions and paths are possessive, with the same matches,
  so a 1 MB input no longer takes up to 147 MB. A test reads every pattern compiled at import
  under `src/zab`, `workshop/admin` and `workshop/adminserver`.

**The admin server and its bots**

- **`!upgrade-server vX.Y.Z sha256=<SHA-256>`, the admin server's in-band upgrade** (#569, PRs
  #889, #893, #894, #898, #901, #902; ADMIN §1.6, §2.2; BOOTSTRAP §13.4): requested and approved
  by one deployer on the global admin bot, as a server plan holding every workshop's lock, from
  the release after this one. A compromised bot can have only a correctly signed release of the
  `release` pattern installed, newer than the running one: the in-band upgrade only goes
  forward, and a rollback is `deploy.sh --downgrade` from a deployer's machine (`downgrade` is
  refused, with that pointer). The `sha256=` check makes a deployer's request install only the
  diff they reviewed, but it is no secret (a refused plan shows it), so it binds an honest
  request, not a compromised bot:
  - **the plan helper** (`zab.admin.upgradehelper`, root, sandboxed: it reads only the deploy
    key of `secrets/`, and no IMDS) fetches exactly the release's tag and the running one from
    `release_repo` with the server's own read-only deploy key and GitHub's pinned host keys,
    makes `deploy.sh`'s checks again, checks the running tag against `deploys.jsonl`, and has the
    running release's `deploy.sh --review` the release since it. The plan is refused unless the
    review's SHA-256 is the deployer's `sha256=`. It shows both tags (object, commit, signer and
    key fingerprint), the SHA-256, the privileged diff, whether `render_policy.py` changed, and
    the release's CHANGELOG section. A tag the server has taken is never moved to another commit.
  - **the apply helper** holds the request to the plan helper's record, checks again on the
    server's own copies of the tags, and runs the release's own `deploy.sh` with a bundle of its
    tag: `--build-wheel`, which builds the release's fleet wheel as `zab-build` and places it for
    `!rollout`, then `--server … --in-band P-n`, which installs it as an SSH deploy does and
    records the plan in `deploys.jsonl`. The result shows the fleet wheel's SHA-256. The bots
    post the result and then restart themselves into the new release.
  - **`admin.toml`'s `release_repo`** (`git@github.com:OWNER/REPO.git`), optional: unset, the
    in-band upgrade is off.
  - **End-to-end scenario A10b** runs it on the admin rig, with A10's refusals in-band.
- **`new_workshop.py` puts its request in place without ever giving it two names**
  (`renameat2(RENAME_NOREPLACE)`, #569, PR #898), as `upgrade_server.py` does.
- **The automated month-end** (#570: PRs #817, #841, #829, #835, #839; ADMIN §11.5, ORGANIZERS
  §5.7). A kept VM ends at its date by itself, once a schedule is approved.
  - **`!keep-until DATE|none SEL`** (PR #817) sets a row's end in the roster's new `keep_until`
    column: `2026-11-30`, which ends at 15:00 UTC, `2026-11-30T18:00` in UTC, or `none`. `!roster
    import` takes the column, and `!roster show` lists it as `kept until`. Its plan says how its
    rows end, from the schedule as the plan finds it (#868, PR #871; ORGANIZERS §5.2, §5.7): with
    no row scheduled, that nothing ends on its own; the rows the schedule holds at that end
    already, with their warnings; a row in the month-end run applying, as ending now; a row in a
    run cut short, which a later look resumes unless this plan applies first and drops it out
    (`!month-end cancel` stops either); and the rows the schedule won't end then, which only a new
    `!month-end schedule` or a `!retire` ends.
  - **`!month-end schedule`** (PR #841), destructive, with the phrase `month-end <n>`, covers
    every row in service with a `keep_until`; `!month-end show` lists the schedule, and
    `!month-end cancel SEL` takes rows out at once, from an approver of the workshop.
  - **The warnings** (PR #829): the workshop's bot sends each participant a DM 7 days before the
    end, or at once when the schedule is approved later, and a reminder a day before, unless the
    notice went within 36 hours of the end; each a new message, never sent twice. A row with no
    Zulip ID, or whose DM Zulip refused, still ends: the schedule's topic names it, for the
    organizers to tell. A row whose `keep_until`, Zulip ID or bots changed since the approval
    drops out.
  - **The runs** (PR #835): at its end, each row runs `!retire`'s steps, as a plan of the bot's
    own in the schedule's topic, each teardown at least 5 minutes after its row's protection
    came off. A run that a restart interrupts resumes at the bot's next look, each row at its
    first unfinished step. A notice cut short by the bot's downtime names an end a day after
    the notice, and the row runs then (#840, PR #852).
  - **End-to-end scenario A17** (PRs #839, #863) runs it on the admin rig.
- **A month-end warning that Zulip refused stops its row** (#883, PRs #908, #912; ADMIN §11.5,
  ORGANIZERS §5.7). A notice or a reminder refused at every try (3, a minute apart) no longer
  counts as given: its row stops before any step, its VM in service, and the schedule's topic
  says so, with `!retire <row>`, or `!keep-until`, then `!month-end schedule`, which tries it
  again (a reminder only until the end: still refused then, it keeps its row stopped). A row
  with no Zulip ID still ends at its date without a warning: the schedule's plan now names
  every such row in its first note, which says first that approving it ends them.
- **Each step of a `!retire` is on the audit log as it ends** (#837, PR #849; #855, PR #860;
  ADMIN §2.4, §2.8). A `retire_step` record per row and step, from which the ledger marks the row
  uninstalled, synced or retired in place, so that a hard stop loses none of it; a month-end run
  writes them too. After a restart, a cut `!retire` says what it did to each row and what to
  send.
- **A stopped `!retire` row's advice keeps the plan's words** (#820, PR #827; ORGANIZERS §5.3,
  §5.6): `export` until its archive is in, `unsynced` when the plan had it, and the way back into
  service first when its participant must change what the export refused.
- **Roster plans apply one at a time on the server** (#646, PR #793; ADMIN §2.4), so that two
  workshops approving at once can't both take one free slug: the second waits, then goes stale.
- **`!status` keeps room for the lines under its table** (#767, PR #787): an answer at Zulip's
  limit keeps its footer.
- **`admin.toml`: one organization per files host** (#771, PR #789; ADMIN §2.1). Workshops that
  share a `refserve_url` must share their `github_org`, compared ignoring case.
- **The server's uv is 0.13.7** (#816, PR #853; DECISIONS *Pins*). uv 0.11.24's built-in roots
  hold emSign ECC Root CA - G3. The server's uv installs only hash-checked wheels, so what it
  installed was never at stake; VERIFY V9 holds with 0.13.7. `deploy.sh` refuses a binary whose
  version isn't the pin, and `--wheel` notes a laptop uv other than 0.13.7.

- **The export check matches hard links by their exact name** (#819, PR #887; ORGANIZERS §5.6).
  A tree with names that differ only in case (`a.md`, `A.md`), one of them with a second name (a
  hard link), was refused when the export listed the second name first and `a.md` before
  `A.md`: `a.md` was then the hard link, and `A.md` lay at its name regardless of case. The
  export lists the VM's directory order, so a retry was refused again (#802). Every order now
  passes, re-packed as before. A member at or under an earlier symbolic link's name in another
  case is still refused.
- **The export check refuses a name or link target that tar readers read two ways** (#888, PR
  #892). A crafted archive can give a member's name or a link's target twice, as a GNU long name
  or long link record and a PAX attribute, or in two headers of one kind, which GNU tar and
  Python's `tarfile` choose between differently; or a header's `prefix` field, which `tarfile`
  joins to the name and GNU tar, without POSIX's magic, doesn't. Such a member is now refused,
  with its name. GNU tar, `tarfile` and libarchive (bsdtar) write none, except GNU tar's
  incremental archives (`--listed-incremental`), whose names `tarfile` misreads: those are
  refused too. `export.sh` doesn't make them. If a Python update ever hides the headers from the
  check, every archive is refused, and `deploy.sh`'s self-check of the archive check fails.

**Trust stores** (#671, PR #815; #816, PRs #853, #856; SPEC §12.1)

- **certifi 2026.10.23 wherever zab pins it:** `uv.lock`, the image's `venv-requirements.txt` and
  `certbot-requirements.txt`, lean-lsp-mcp's environment, and a floor in
  `workshop/waker/requirements.txt`. An offline test requires every requirements, constraints,
  lock, `.in` and `pyproject.toml` file that names certifi to pin that release, or bound it from
  below there.
- **The image's trust stores are checked** (`workshop/ami/README.md`, *Smoke test*):
  `files/bin/trust_stores.py` fails on a bundle that holds a distrusted root. `build.sh` runs it
  on `/etc/ssl/certs` after the system packages, and its smoke test on that and on the certifi of
  every Python environment it creates, on a uv-managed CPython's, if one is installed, and, with
  Sage, on the bundles that conda's certifi and pip's vendored certifi return in each of
  miniforge's environments. With Sage, miniforge's environments get `ca-certificates` and
  certifi 2026.10.23 or newer, and pip 26.2.2 or newer. The smoke test fails a uv older than
  0.13.4.
- **`workshop/admin/trust_fix.py`, new** (PR #856; `workshop/admin/README.md` §10): a VM's
  trust stores brought to a new image's, over SSH with the host key pinned, a dry run unless
  `--apply`. It changes only what is older: `ca-certificates`, uv (to `deploy.sh`'s pin),
  certifi in `~/venv`, `/opt/certbot` and each uv tool's environment, by `uv.lock`'s hashes,
  conda's two environments with Sage (where conda also updates openssl, and its solver may move
  other packages of `sage`), then the image's check. A step that would download through
  a store still holding the root is blocked. Software an agent installed that holds the root is
  reported as left. One run at a time on a VM, and each `--apply` holds off its idle stop.
- **The trust fix repairs the apt source first** (#947, PR #957; `workshop/admin/README.md`
  §10). Where its `--apply` will run `apt-get update` (`ca-certificates` older than the fix's
  floor), it first runs the release's `apt_repair.py` as a rollout does, sent inside its remote
  half, from a directory of root's own: on a VM of the Oct 19 image, the expired Macaulay2
  source would otherwise fail the update, and the rollout that removes it comes after the trust
  fix. Its line comes under the table, but for `apt: nothing to repair`; a failed repair asks for
  a rerun. Whatever it says, the update runs, and one that still fails stops that step as before.
  The look under the table covers the repair's processes too.
- **Claude Code's own CA list on the system store** (#882, PR #885; `workshop/ami/README.md`,
  `workshop/admin/README.md` §10). The image's managed settings, written by `build.sh` and the
  first boot, set `CLAUDE_CODE_CERT_STORE=system`, every other key of the file kept. The
  requests that take Claude Code's own CA list then trust the system store alone, not also
  Claude Code's bundled roots. On 2.1.283 those requests were seen to include the messages API
  and its settings fetches. A request without that list, such as a plain `fetch`, still gets
  the bundled roots (*Known limits*). For VMs already running, `trust_fix.py` has a fifth step,
  `claude store`, which merges the key into the file where it isn't `system`, and leaves a file
  that isn't a JSON object as it is; where there is no file, `--apply` writes one holding that
  key alone (`absent -> system`), and the run prints the command that puts the image's file,
  with its other keys, in its place. The smoke tests and `trust_fix.py`'s
  check require the key, and a certificate that `agent` reads from the system store: with the
  store empty or unreadable, Claude Code falls back to its bundled roots.
- **A guard on CA variables** (#882, PR #885). Both smoke tests fail, naming the variable, when
  `SSL_CERT_FILE` or `CODEX_CA_CERTIFICATE` is set for `agent`: in its login shell, its user
  manager's environment, which `zab.service` inherits, or `zab.service`'s own `Environment=`
  (`files/bin/ca_env.py`). Either variable adds roots to the system store's, and Codex 0.157.1
  then also trusts reqwest's built-in roots, emSign ECC Root CA - G3 among them (#859).

**Deploying**

- **`deploy.sh --expect-diff-sha256 SHA` and `--with-wheel`** (#772, PR #798; ADMIN §1.6,
  `workshop/adminserver/README.md`): a deploy refuses, before its prompt, a diff whose SHA-256
  isn't the one you reviewed, and doesn't page it again; `--with-wheel` builds the fleet wheel
  before the prompt and places it after the deploy, under one confirmation. Every option that
  takes a value refuses an empty one.
- **`--base-signers FILE`, after a deployer key is replaced** (#587, PR #810, PR #823; BOOTSTRAP
  §17): the base may be signed by a retired key, never the release deployed, and must then be
  the release the server runs, at the commit its deploy record names.
- **The deployer's machine needs `python3` 3.12 or newer** (#781, PR #797; BOOTSTRAP §1), the
  package's own floor.
- **`deploy.sh --build-wheel`** (#569, PR #901; DECISIONS D26, amended): the server builds a
  release's fleet wheel itself, for `!upgrade-server`'s apply, as `zab-build`, which holds no key,
  after the IMDS rule's check, with the hash-pinned backend of a deployer's `--wheel`. Root
  places only its own copy, checked to be a wheel of the release: its name, version and tag, and
  the zip's integrity. A laptop's `--wheel` still places one built elsewhere.
- **`workshop/adminserver/upgrade.py`: a release reviewed, signed, verified and pushed** (#772,
  PRs #884, #886, #907, #914, #929; the adminserver README). It reaches no server. The deploy
  upgrades the server from the copy it makes, `~/zab-vN`. `!upgrade-server`, from the next
  release on, never reads that copy: it fetches the release's tags from `release_repo`, so the
  tag `upgrade.py` pushes to origin serves it where origin is `release_repo`. Run on the deployer's machine, from the signed copy
  of the release the server runs, with `python3 -I`: `--setup` once per machine, then
  `upgrade.py vN --commit C --review-sha256 SHA`. It refuses any other copy, with the lines that
  make the right one; fetches origin's tags beside the clone's own, never over them; reviews C
  with that copy's `deploy.sh` and compares the review's SHA-256 with the release message's, on
  every run (paged until vN is signed); signs vN through an agent that holds the dedicated key
  alone, once you type the version; checks the tag itself, never git's exit status (git 2.43
  exits 0 after a failed signature); pushes it with your terminal's own agent, unless origin has
  another tag of C, such as the public repository's, whose signer it names (BOOTSTRAP §9): one
  with no fingerprint to check, with no SSH signature or one that doesn't check, it calls an
  anomaly to investigate in a repository you tag yourself (#895, #910); and makes `~/zab-vN`. A
  vN of another commit, origin's or the clone's, stops it before the review. Each phase checks
  first whether it is done, so a rerun goes on. It uses its own agent once that accepts
  connections, and its fetch starts no git maintenance, which from git 2.54 on prunes worktrees
  in the background and could make its `git worktree add` of `~/zab-vN` fail (#920).
  It signs and pushes the tag in the repository the release was made in; with `release_repo` the
  public repository, the tag the server fetches is the one the release's publication signs, which
  `upgrade.py` doesn't make yet (#960).
- **Releases from the public repository** (#958, PR #961; BOOTSTRAP §13.4, ADMIN §1.6).
  `release_repo` may be the public repository, `MathAgents/zulip-agent-bridge`, for its owner's
  server, with a read-only deploy key there; nothing is pushed for the server. BOOTSTRAP §13.4's
  *Onto the public repository's commits* deploys a published release by hand on a server whose
  running release came from another repository's commit: the review where the running release's
  tag is, a deploy clone of the public repository with that tag and the reviewed commit fetched
  in, a check that the published commit names the reviewed one as its source and is its tree
  with files removed and none the server installs or builds from, then
  `deploy.sh --expect-diff-sha256 <the review's SHA-256> --with-wheel`. The reviewed diff covers
  the release paths alone, never commits, so the same SHA-256 holds across the two histories;
  the check covers the fleet wheel's other inputs. `deploy.sh`, the upgrade helper and the loader
  are unchanged, and `release_repo` unset still turns the in-band upgrade off.
- **`ssh-rule.sh --group-name NAME`** (#772, PR #880; BOOTSTRAP §3.1) finds the admin server's
  group by another name than `zab-admin`, still by its `zab-admin` tag key. After an interrupt
  or a dropped connection, `deploy.sh`'s note on the fleet wheel says to let a deploy that may
  still be running end, and gives the `--wheel` command; the adminserver README lists the four
  outcomes.

**Workshop scripts**

- **These scripts no longer default to the first deployment** (#808, PR #831): `launch.py`,
  `teardown.py`, `protect.py`, `power.py`, `grow_disk.py`, `spare_idle_stop.py`, `adopt_spare.py`,
  `import_key_pair.py`, `status.py`, `roster_import.py` and `roster_sync.py` require `--tag`, and
  all but `status.py` `--region` too; `build_ami.py` requires `--tag`, `--region` and, to build,
  `--name`. A roster row with a VM and an empty `region` cell still reads as `us-west-2`.
  `push_waker.py` keeps its defaults, `nt-agents-2026` and `us-west-2`, which the admin bot
  overrides with `--workshop` and `--region`.
- **A rollout repairs `apt-get update` on VMs from the Oct 19 image** (#947, PRs #949, #956;
  `workshop/admin/README.md` §2.2). That image left `/etc/apt/sources.list.d/macaulay2.sources`
  on Launchpad's snapshot of the Macaulay2 PPA, which Launchpad no longer serves, so every
  `apt-get update` there exits 100 and an `apt-get update && apt-get install …` fails with it
  (#945). Each release rollout now runs `apt_repair.py` as root. It reads that file as apt
  does, and where its sources are the expired snapshot and nothing else, it holds the installed
  macaulay2, macaulay2-common, gfan, msolve and libmsolve3 (`apt-mark hold`), then removes the
  file; their packages stay as they are. A hold that fails, or a `dpkg-query` that can't read
  dpkg's database, keeps the file for the next rollout and is a failure in the row. A file
  naming the snapshot beside other sources, a link or another kind of file is left alone and
  noted (`apt: kept …`); any other file, or none, is left quietly. The trust fix runs the same
  repair before its own `apt-get update` (PR #957, under *Trust stores*). A new image carries no
  such source (*Building an image*, below).
- **Building an image: Macaulay2's packages and PARI's data from pinned releases** (#945, PRs
  #946, #950, #951, #952; `workshop/ami/README.md`, *Macaulay2's packages* and *PARI's data
  packages*). Launchpad stops serving a snapshot of the Macaulay2 PPA about 16 days after the PPA
  publishes again (DECISIONS, verification log, 2026-11-07), so `build.sh`'s pin of Oct 18 failed
  every build from Nov 7; PR #946 re-pinned it to `20261106T000000Z` in the interim. A new image
  installs macaulay2 and macaulay2-common 1.26.06+ds-5 (packaging changes only, against the
  Oct 18 image's -2), and gfan and msolve as before, from the GitHub release
  `deps/macaulay2-1.26.06+ds-5`, every file checked by its SHA-256
  (`workshop/ami/files/apt/macaulay2-debs.sha256`); it holds them, keeps their source packages
  in `/usr/src/macaulay2-ppa`, and keeps no apt source for the PPA (PR #950).
  `workshop/ami/m2_debs.py capture` takes a new set from Launchpad into such a release (PR #951).
  PARI's five data packages, which PARI's site keeps under no versioned name, come from the
  release `deps/pari-data-20261107`, with PARI's signatures, and `build.sh` downloads from PARI's
  site only one that is missing or doesn't match its pin (PR #952). `build_ami.py` fetches both
  with the deployer's `gh` before anything is created in AWS, from the repository its checkout's
  `origin` names (`--deps-release`, `--deps-dir`, `--pari-data-release`, `--pari-data-dir`): check
  `gh auth status` first. The public repository holds no such release yet, so a build from a
  public checkout stops at that fetch, before anything is made in AWS: name a repository that
  holds them, `--deps-release OWNER/REPO@deps/macaulay2-1.26.06+ds-5` and
  `--pari-data-release OWNER/REPO@deps/pari-data-20261107`, or pass their files with
  `--deps-dir` and `--pari-data-dir` (`workshop/ami/README.md`).
- **Building an image: PARI's fallback and the host key** (#945, PR #948; #953, PR #954).
  `build.sh` fetches a PARI/GP release that a newer one has replaced from `pub/pari/OLD/<major.minor>/`, where PARI keeps it; the
  fallback looked in `unix/OLD/`, which doesn't exist, so a build would have failed once the
  pinned release left `unix/`. `build_ami.py` scans a fresh instance's host key every 5 seconds
  for up to 2 minutes, since its port 22 can accept before its first boot serves the key, and
  says how long it tried when it gives up.
- `provision_repos.py` reports an invitation's transport failure in its row, and a launch's
  first boot no longer adds a second `/swapfile` line to `/etc/fstab` where the first is separated
  by a tab (#799, PR #812).

**Docs**

- A bot's owner can reactivate it, and ADMIN §3.3 gives a retired row's way back (#762, PR #790;
  #799, PR #812). ORGANIZERS §5.6 explains the archive check's refusal of case twins (#802, PR
  #809). The files host's update keeps its AWS profile apart from the share probe's directory,
  and ORGANIZERS §3.4 says what a failed invitation does (#768, PR #794). Six of the docs audit's
  last findings (#691, PR #807), and the rest of it (#808, PR #831): README says which part of
  each release's notes concerns your own machines.
- `build-constraints.txt`'s regeneration command names Python 3.12 (#799, PR #848); no pin
  moves.
- BOOTSTRAP §13.4: the in-band upgrade's deploy key, `release_repo`, each release's commands,
  and when `deploy.sh` is still the way (#569, PR #902).
- SPEC and ADMIN describe v0.2.19; ADMIN lists the month-end and `!upgrade-server` as built.

**Tests and CI**

- End-to-end scenario 17, sub-agents across a turn's end (#660, PR #838), with parts for `!stop`
  with no turn (PR #851) and after a bridge restart (PR #861).
- The end-to-end runners wait for steady SSH before deploying, and rerun a connection that fails
  (#690, PR #800; #804, PR #826).
- The IMDS rule's nftables tests run on CI (#785, PR #796); the live AT-8 tests skip, their
  channel archived (#672, PR #792); flaky waits made robust (#782, PR #791; #745, PR #788; #805,
  PR #811; #843, PR #844); CI's full run gets 25 minutes on `main` and 20 on a pull request
  (#845, PR #846).
- The end-to-end harness names a Codex turn that OpenAI refused with a 429, and runs that part
  once more (#842, PR #866); the admin tests read the audit log under its lock (#874, PR #875).
- CI bounds and retries its apt, pip and uv steps (#900, PR #903); test children and fakes wait
  for a signal in 10 ms sleeps, never one of 30 s (#890, PR #905; #910, PR #913); the
  end-to-end waits tell a rig-side Zulip failure from the bridge's (#877, PR #906); probes of
  background jobs as transient user units (#655, PRs #925, #931, #937).
- The admin end-to-end suite models releases from the public repository (#958, PR #961): A10
  reviews its good rc in the rig's repository and deploys its exported commit from a deploy
  clone, and A10b's tags are exported commits with signed tags; offline, the hand deploy across
  the two histories, the bundle the server gets (the public history alone) and BOOTSTRAP's steps
  themselves are tested.

**Known limits**

- **The agent CLIs' trust stores** (#816, #859; DECISIONS, verification log, 2026-11-06).
  Claude Code 2.1.283, the image's pin, trusts its bundled roots, among them emSign ECC
  Root CA - G3, as well as the system store, for the API connections checked; 2.1.304 is its
  first release without G3. Codex 0.157.1, as the image configures it, trusts the system store
  alone on the API connections checked, though G3 is among its built-in roots, which
  `SSL_CERT_FILE` or `CODEX_CA_CERTIFICATE` would bring in; and, from its source, not run, its MCP
  HTTP client retries with them after a TLS protocol-version alert, which isn't authenticated.
  0.164.0 is its first release without G3. Since #882, where the managed settings set
  `CLAUDE_CODE_CERT_STORE=system` (an image built since, or after `trust_fix.py --apply`) and
  the system store isn't empty, Claude Code's requests that take its own CA list trust the
  system store alone; a request without that list, such as a plain `fetch`, still gets the
  bundled roots.
- **`trust_fix.py` reaches only roster rows:** a spare launched from an older image gets the fix
  after its `!adopt-spare`, whose own rollout still went through the spare's old uv.
- **Lazy reopen** (#632): a terminal's Codex turn on a thread the bridge hasn't loaded since its
  start reaches no topic, and a topic whose thread a terminal loaded first is refused until that
  terminal quits (`!status` says what to do).
- **The identity record within one run** (#830): if the bridge is away for longer than the
  app-server's unload delay, a minute, and another client loads the thread meanwhile, the record
  still vouches for it. Codex 0.157.1 reports neither a load's time nor its client.
- **Codex sub-agents** (#660): an interrupted sub-agent's commands keep running, and the answer
  of a sub-agent that ends after its parent's turn isn't posted (#655). The agents' instructions
  still say that `!stop` doesn't end a Codex sub-agent (#668).
- **The month-end:** the schedule makes no archive (`!retire <row> export` does), and it lives in
  the server's `state.db`, which the backups leave out: a rebuilt server has no schedule, and the
  organizers approve one again.

**Corrections to earlier notes**

- **0.2.10, retired rows** (#762: #790, #799). The notes said a retired row's bots stay
  deactivated "since only a Zulip organization administrator can reactivate them". A bot's owner
  can too, and the bots a `!retire` deactivates are the provisioner's, whose key is on the admin
  server: a deployer reactivates them there, after clearing the row's `host` and `ip` and before
  its `!launch` or `!adopt-spare` (ADMIN §3.3). No command of the admin bot reactivates a bot. A
  reactivated bot keeps its key, so every copy of that key works again, the server's backups'
  included; `zulip_provision.py --no-rebind --regenerate-keys --only <slug>` replaces it when
  that isn't wanted (ADMIN §3.3).

## 0.2.18 — 2026-11-04

0.2.18 is the first release published in the public repository, `MathAgents/zulip-agent-bridge`.
What is new since 0.2.17: the GitHub organization as a setting of the files host and the bridge
(#693), Python 3.12 or newer (#774), the CHANGELOG as release notes (#773), signed release tags
with the maintainer's key in SECURITY.md (#776), the last of the docs audit's findings (#691), and
end-to-end scenario 9's share-link checks (#775). For a deployment under `MathAgents`, what the VMs
run changes only at a VM's next `!rollout`: the agents' instructions (their math notation, and the
file server named without its host), and `config.toml`'s `refserve_owner`, written at the
bridge's own default.

**Upgrade notes.** Python 3.12 or newer is required. The files host's service needs its
organization before it restarts on this release: `ZAB_FILES_ORG=<org>` in
`/etc/zab-files/zab-files.env`, owned by root, mode 0644, which `workshop/files/README.md`'s
*Updating a running server* writes in its step 3. Without it, the service exits with status 78 and
stays down. Before the first `!rollout` or `!adopt-spare` of this release, check that each
workshop's `github_org` in `admin.toml` is the organization its file server serves: both now write
it to the VM's `config.toml`.

**Changes since 0.2.17**

- **The GitHub organization is a setting of the files host and the bridge** (#693;
  `workshop/files/README.md`, SPEC §10.7, ADMIN §2.1). The files host fetched snapshots only from
  `MathAgents`, and the rollout never wrote the bridge's `[render] refserve_owner`, so a
  deployment under another organization had its file links silently off.
  - **The files host** has no built-in organization: `--org`, or `ZAB_FILES_ORG` from
    `/etc/zab-files/zab-files.env`, names it, and every GitHub access uses it: the snapshots'
    fetches, the share store, the hourly gone and share checks, and the recheck. Without a valid
    name, `server.py` logs what to set and exits with status 78 (`EX_CONFIG`), which its unit
    doesn't restart; at its start it logs `serving the repositories of <org>`. With no
    organization, nothing is ever taken for gone or revoked. `selftest.py` requires `--org` and
    `--url`; `--url` no longer defaults to one host.
  - **The rollout:** `push_config.py --refserve-owner ORG` writes `[render] refserve_owner` beside
    `refserve_url`, `MathAgents` by default, and the admin bot passes each workshop's `github_org`
    on `!rollout` and `!adopt-spare`.
  - **The agents' instructions** name "the workshop's file server" rather than a host.
- **Python 3.12 or newer** (#774). `requires-python` is `>=3.12`, and CI tests 3.12, 3.13 and
  3.14. The workshop image and the admin server are Ubuntu 24.04, with its Python 3.12. On 3.11,
  `asyncio.wait_for` can lose a cancellation, so that a `zab run` stopped at the wrong moment
  could hang at its shutdown (#498): that case is gone with 3.11. `uv.lock` drops the 3.11
  wheels of two dependencies, at the same versions.
- **The CHANGELOG is release notes** (#773): each release's section holds its summary, the
  upgrade notes any deployer needs, and its changes.
- **Signed release tags** (#776; SECURITY.md, *Verifying a release*). The public repository's
  release tags are signed with the maintainer's SSH key. SECURITY.md publishes its public half,
  its fingerprint and the `allowed_signers` line, with the commands that verify a tag and what
  each outcome prints. `git tag -v` checks the signature, not the tag's name: check that its
  `tag` line is the version you asked for. BOOTSTRAP §9 points a deployer who takes the
  maintainer's review as their own to it; one who reviews a release themselves still signs their
  own tag.
- **Docs** (#691). README opens with a diagram of personal use, zab and its bots on your own
  machine, before the workshop's. NEW-WORKSHOP loses its last references to one deployment and
  links every reference. CONTRIBUTING says that the offline suite needs a git clone and that the
  maintainer runs the live and end-to-end suites. SECURITY links the private reporting form, says
  what to do without one, and which uses of a files host's links are vulnerabilities; a browser
  that has opened a share link keeps its copy after the link is revoked.
  - **The agents' math notation** (`workshop/ami/files/agent-instructions.md`, installed by each
    rollout): in replies, math as Zulip writes it, `$$...$$` inline and a `math` code block for
    display; in Markdown files, as GitHub does, `$...$` inline and `$$...$$` for display.
- **End-to-end scenario 9** (#775) reads a share link wrapped in Markdown emphasis, and confirms
  the share with `zab share --list` on the VM, not the turn's status line, which shortens
  commands.

## 0.2.17 — 2026-11-03

0.2.17 includes 0.2.16, a hotfix release with #754 alone (its section, below). What is new
since 0.2.16: the waker's start-up memory (#717), the spares' own idle stop (#715, #607),
addressing (a typed `@claude` is a mention, and a message without one goes to both agents: #713),
one fork topic for both agents (#712), "Start here", a workshop's own gift step and commands as
people type them (`!Login`, `` `!login` ``: #709), `mention_after_s` (#711), participants as their
repository's admins and the file server honoring a deletion (#714), share links (#710), `!btw`
(#716), `!rollout`'s defaults (#704), nothing to change as a success (#708), the SSH rule in one
command (#674), moving bots with an administrator's key (#758), and a status table of 50 lines
(#764).

**Upgrade notes.** The role's policy is unchanged, and no server unit is new. Deploy the release to
the admin server before adding any of `admin.toml`'s new optional keys (`gifts_step`,
`mention_after_s`, `spare_idle_stop`; ADMIN §2.1): an older loader refuses the file, and its bots
exit at their start. Update the files host (`workshop/files/README.md`, *Updating a running
server*) before rolling the release out to the VMs, since `zab share` needs it. After the
rollout, one `!provision repos invites-only all` per workshop makes each participant their
repository's admin (#714), and one `!start spares` gives the spares a workshop already has their
own idle stop (#715).

**Changes since 0.2.16**

- **The admin bot's status table shows 50 lines, not 40** (#764; ADMIN §2.4, ORGANIZERS §2.2,
  §3.6). `!status all` on a workshop of 41 VMs showed 39 rows and attached the other 2, though
  a workshop is planned at about 40 participants. The table, its header included, is now cut at
  50 lines, in `!status`'s answer and in a plan's status read: a workshop of up to 49 VMs shows
  whole, at about 80 characters a row well inside Zulip's 10,000. A plan's dry run, a script's
  output and an apply's result are still cut at 40 lines.
- **Operators: moving bots needs an organization administrator's key** (#758; ADMIN §8.4, V15).
  Since Nov 2, Zulip Cloud refuses to change a bot's owner for any key but an organization
  administrator's or organization owner's, the bot's own owner's included: `400
  UNAUTHORIZED_PRINCIPAL`, "Must be an organization administrator". Zulip's open-source code
  still lets the bot's owner do it, so the change is Zulip Cloud's own. `move_bots.py` now reads
  the caller's role: a key that isn't an administrator's is said so, and its dry run fails when a
  bot would move; with `--apply`, a row Zulip refuses fails with that cause, not a bare Zulip
  error. Run it with an administrator's or organization owner's key. The admin end-to-end
  scenario A18 no longer moves bots, since the rig's test users are a Moderator and a Member: it
  starts from the bots the move would leave, the test provisioner's, runs the move's dry run, and
  names the `--apply` as needing an administrator's key.
- **Status messages, every edit bounded** (#754): shipped in 0.2.16, below, and not new here.
  0.2.17's code for it is 0.2.16's, line for line.
- **The file server honors a deletion or a transfer** (#714). A request for a snapshot it has
  already mirrored never asks GitHub, so every snapshot fetched before a participant deleted or
  transferred their repository stayed readable for good. Now, every hour, the server looks up
  each mirrored repository with the GitHub API, and removes the mirror of one that is gone,
  within about 65 minutes; its links then answer 404. Gone is a 404, or a redirect to another
  owner, confirmed by a second 404 after the token has read another private repository of the
  organization, so a failure, an outage or an expired or revoked token never removes one, and a
  check never removes more than 3 mirrors, or a quarter of them, as gone at once: it names those
  it keeps, for a deployer to check. A repository re-created
  under the same name has another GitHub ID, so the old one's mirror goes too. A deployer removes
  one mirror at once with `server.py purge <repo>` (`workshop/files/README.md`, *Operations and
  bounds*). A copy a browser has already opened can't be recalled.
  - **Upgrade:** the files host's update (`workshop/files/README.md`, *Updating a running
    server*), with no unit, Caddyfile or token change: the token already reads the repositories'
    metadata. The first check fetches every mirror once.
- **A typed `@claude` or `@codex` is a mention** (#713). In a channel, `@claude` or `@codex` typed
  out, without picking the bot from Zulip's typeahead, is a mention of the sender's own Claude or
  Codex, as `@**Claude · alice**` is: in any case, anywhere in the message, and wherever a mention
  counts, commands and asides included (`@claude !stop`, `@codex // a note`). Not in code, escaped
  (`\@claude`), part of a word (`@claudette`, `x@claude.ai`), in a link
  (`https://medium.com/@claude/…`) or in a quote (SPEC §4.5, "Mention detection").
  - **Quotes.** A mention in a quote, a ```` ```quote ```` block or a `>` line, no longer counts,
    a completed one included. Zulip silences those, so the quoted bot never had Zulip's mention;
    the other bot used to count it, and ignored the message as one for the quoted bot, which
    ignored it too. A quoted mention of the bot stays in the prompt as it was.
  - **DMs.** A DM command may follow a typed mention of the bot's own kind: `@claude !login` to
    Claude's bot is `!login`, for the bridge, its sign-in and `zab sentinel` (SPEC §4.6).
  - **The waker** gives a typed mention its bot's ⏰, as a completed mention (SPEC §13.4.1). It
    takes a bot's kind from its configured name, `claude-<slug>` or `codex-<slug>`, as
    `push_waker` writes them.
  - **Upgrade.** The bridge reads typed mentions on a VM from its next `!rollout`. The waker reads
    them once the admin server runs this release; until then, it gives a message with a typed
    mention the ⏰s of one without a mention. "Start here" drops "and pick the one with your name"
    for workshops provisioned after this release.
- **A message without a mention goes to both agents** (#713). In a channel where the participant
  is the only person, a message that names no bot, by a completed or a typed mention, goes to each
  of the VM's bots, whatever the topic's earlier messages addressed: name a bot and only that one
  answers, name none and both do (SPEC §4.5 rule 6.2, "A message without a mention"). Before, a
  follow-up went to the bots that the topic last addressed, which nothing showed.
  - **A new session.** An agent without a session in the topic starts one, with the co-addressed
    note and the topic's messages since as context. In a fork's topic too: an unmentioned
    follow-up brings the other agent in, without the parent conversation (SPEC §7.11); an
    unmentioned `!fork` forks both, into one topic (#712, below).
  - **Commands** without a mention go to both, and an agent that a command doesn't concern says
    nothing: `!stop` with no turn running, `!model` or `!effort` with a value its backend
    refuses or, for Codex without its model list, can't check (a named command still accepts
    it), a command for a session it doesn't have where the other agent has one, `!new` where it
    has one. `!help`, `!vm` and `!tools` are answered once, by the first bot by name (Claude).
    `!handover` with both agents in the topic is refused once, asking to name one, since both
    would write `HANDOVER.md` in the topic's one worktree. The others answer from each agent
    (SPEC §4.6, "Commands without a mention"). The help's first line says so; rule 7's refusal
    reads "No session here: write a prompt to start one; !help lists the commands.", and
    `!fork`'s "No session here to fork: write a prompt to start one, then !fork it; …";
    `!detach`'s reply adds "Mention me to start a new session in this topic."
  - **Unchanged:** a mention keeps a message to the bots it names; a channel with other people
    needs a mention for every prompt; asides, DMs, bots and other senders; a Codex not signed in
    stays out, silently; after `!detach`, that bot waits for a mention in the topic. With the
    kill switch (`multi_party = false`), a message without a mention goes to the agents that have
    a session in its topic, and starts none.
  - **The addressee record** (`topic_addressing:<bot>:<stream>:<topic>` in each VM's store) is
    no longer written or read; the rows a VM has stay, unread. So is the search for another
    bot's moved card that a new topic's first message made (#687). A bridge reuses an agent's
    sign-in answer for 5 seconds, so that a catch-up's messages without a mention wait at most
    once for a Codex daemon that is reconnecting, and forgets it when that agent's `!login`
    ends.
  - **The waker** gives a message without a mention a ⏰ from each bot that allows its sender,
    and no longer reads its topic's history (#683's lookup, up to 12 requests per wake, went;
    SPEC §13.4.2).
  - **Docs:** the quickstart ("Type @claude or @codex to talk to one agent; a message without
    either goes to both."), ORGANIZERS §3.8 and the waker's section, SPEC §4.5, §4.6, §7.11,
    §13.4, AT-2 and AT-24.
  - **Upgrade.** The bridge's rule reaches a VM at its next `!rollout`. The waker's reaches the
    fleet with the admin server's upgrade to the release, which changes no unit, config or
    `release-paths` line for it. Until both run it, a message's ⏰s may follow the old rule; the
    wake is the same.
- **One `!fork`, one fork topic** (#712). A `!fork` that both agents get (no mention, where the
  participant is the only person in the channel, or a mention of each) forks both into one topic,
  `<topic> ⑂ 1` or `--name`'s, in one worktree. Before, each agent forked into a topic of its own,
  with its own copy of the files, and with `--name` the second was refused (Harvard, Oct 31).
  - **How.** The first bot to fork makes the topic and the worktree, as before, and records its
    fork of the message in the store (`fork_of_message:<message id>`). The other finds it there and
    forks its own session into that topic and worktree, as a session another bot starts in a fork
    topic does; its card says it works in the other agent's files and branch. The parent topic
    gets one `⑂ forked to` line, and each agent's first answer there is reported to that agent's
    session in the parent topic, as before: two lines when both answer (SPEC §7.11).
  - **When one can't fork** (no completed turn yet, a session in error), it says why in one ⚠️ line
    and the other forks alone, as before. A `!fork` that waited for its session to reopen joins
    the other agent's fork when it runs, if that is still in its topic and its worktree exists, and
    its agent starts from the files as they are then, which may hold the other agent's first turn;
    its `!diff` starts there.
  - **Unchanged:** a mention forks only the agent it names (`@claude !fork …`); a `--name` that
    another `!fork`'s topic, or any other session, holds is refused. Fork topics made before the
    release stay as they are.
  - **Docs:** SPEC §4.6, §7.11 and Appendix B.1; the quickstart's `!fork` row.
  - **Upgrade.** A VM's next `!rollout` of the release; the waker is unchanged.

- **`!btw <question>`: a side question about the conversation** (#716), as Claude Code's `/btw`.
  The agent answers from what the topic's conversation already holds, without tools, in a reply
  marked `💬 btw` that links the question; a running turn goes on, and the question and its
  answer never enter the conversation, peer context or a fork's answer (SPEC §7.13).
  - **Claude** resumes a copy of the session that is never saved, with no tools, no MCP servers
    and no hooks: it sees the running turn's progress too (SPEC §9.10).
  - **Codex** answers on an ephemeral fork of the thread through its last ended turn, in one
    read-only turn with approval `never`, told what a running turn has done so far. The fork
    runs without MCP servers, plugins, apps or web search, which work outside Codex's sandbox,
    and is refused unless Codex reports each MCP server off for it; an approval it asks for is
    declined, and a tool it reaches for stops it (SPEC §8.10).
  - One at a time per session (a second waits, with ⏳), no turn slot, 120 s at most; a refusal,
    a timeout or a failure is one ⚠️ line. A side answer taking a minute or more mentions its
    asker, whatever `mention_after_s` says. Each is answered alone: earlier side questions
    aren't replayed, unlike `/btw`'s.
  - `zab history` leaves side questions and their answers out too, and idle stop counts a side
    question as activity.
  - `!help` and the quickstart's command table list it.
- **The spares stop themselves** (#715): at Harvard's workshop, keeping the spares running cost
  money for nothing. ORGANIZERS §3.7.
  - **Their own idle stop.** A spare gets neither the waker nor a row's idle stop, so until now
    it ran until it was adopted, stopped or torn down. Each spare now gets
    `idle_stop.py --spare`, after admin.toml's new `spare_idle_stop` minutes, per workshop: 10
    without it, 10 to 240 (ADMIN §2.1). The rules are idle stop's own; `--spare` only doesn't
    count a missing zab database, which a spare without a bridge has, as a reason to stay up,
    and writes its verdicts to `/var/log/zab-idle-stop-spare.log`.
  - **When it is installed:** by a new step, `workshop/aws/spare_idle_stop.py`, at the end of
    `!launch … spares=N` and of every `!start` of spares (`!start spares`, `!start zab-spare-N`,
    `!start all spares`), each spare named. It skips a spare that is stopped, adopted or handed
    over, waits up to 5 minutes for the others' SSH, pins each one's host key to the
    fingerprints its console printed (`spares.json`), checks on the VM that it is still the
    spare, and installs the timer. The plans' note says so.
  - **The first boot's volume warm-up** now holds every VM up while it can still end (its
    marker `/var/lib/zab-warm.done` missing, and its unit or cloud-init's last stage running):
    a stop would cut it off for good. The verdict says `the first boot's volume warm-up is
    running`. So a spare launched stops itself after its warm-up and its load have settled.
  - **A hand-over replaces the spare's timer.** `push_config.py`'s idle-stop probe reads a
    spare's timer first (`---ZAB-IDLE-STOP-SPARE`): `--idle-stop-default` replaces it with the
    row's where the row's waker is on, and removes it elsewhere, with a note; `--idle-stop N`
    replaces it, as before; an `--adopt-spare` run with neither removes it.
  - **The spares a workshop already has** were launched without it: `!start spares` once, after
    the upgrade, gives each running or stopped one its idle stop (a stopped one is started), and
    each then stops within about 10 minutes. Until then they run as before.
  - **`spare_idle_stop` in admin.toml** only once the server runs this release: an older
    server's loader refuses a key it doesn't know, and refuses the whole file. Without the key,
    a workshop's spares get 10 minutes.
  - **A `!launch … spares=N` that fails** stops before the spares' step: once the cause is
    fixed, send `!start spares`, which gives them their idle stop. The step runs right after
    `launch.py`, before `scan_hosts.py`, so that a failure of the latter doesn't leave them
    without it.
  - **Launch day** no longer needs `!stop all spares`: `!stop all` (ORGANIZERS, "At a glance").
  - **`!adopt-spare` starts a stopped spare itself**, so no spare needs to be kept running for
    a late joiner. Its dry run says `zab-spare-1: stopped, started for the adoption`, and its
    first step, `adopt_spare.py`, starts the spare and waits until it runs and its port 22
    answers, 300 s at most, before the retag. A late joiner's adoption takes about a minute
    longer. A spare `stopping` or `pending` is still refused, now with the wait it needs
    (`refusing: zab-spare-1 is stopping: request again in a minute or two, once it has stopped
    (this plan then starts it)`); 0.2.16's `is stopped, not running: start it first with
    !start …` is gone. The row's idle stop replaces the spare's in the chain's first
    `push_config.py`, under its hold.
  - **The first morning** starts the rows alone: `!start all`, not `!start all spares`
    (ORGANIZERS §3.8).
  - **Admin scenario A20** (#715): a spare launched stops by itself after its warm-up, within
    90 minutes, `Client.InstanceInitiatedShutdown`; the late joiner's `!adopt-spare` of that
    stopped spare starts and adopts it; the adopted VM's idle-stop unit is the fleet's
    (`--minutes 240`, no `--spare`), and the spare's log shows the warm-up's hold before its
    power-off. Its part "a stopped spare is refused at plan time" is gone, with `zab-test-e`.
  - **The cost line names the spares:** `cost (estimate): … · 5 of 44 running · spares: 3 of 3
    running`. Harvard's `8 of 47 running` was 5 of `!status`'s VMs and 3 spares. The collector's
    snapshot counts them apart (`running`, `vms`; `spares`, `spares_running`), and the console
    agrees: the workshop page's cost line, the index's `Running` column (`5 of 44 · spares 3 of
    3`) and a `Spares` line in the fleet totals.
- **`spares.json` forgets what is gone** (#607, with #611's points). `teardown.py --spares-file`,
  which `!teardown` and `!retire` now pass, drops every entry of the scope and region at an
  address it released, written atomically: a spare torn down is no longer offered by `!start
  spares` or `!adopt-spare`, nor taken for a later spare at its recycled address. `launch.py`
  drops another spare's entry at an address it records for a new one, and keeps an entry's own
  fields for the same instance, the `adopted_by` mark of a hand-over by hand included
  (ORGANIZERS §7.2). Admin scenario A9 checks that its spare's teardown removes it from
  `spares.json`. New tests fail if `teardown.py --roster`'s or `adopt_spare.py`'s stale-ip guard
  goes.
  - **A workshop's existing `spares.json`** may hold torn-down spares from before: those whose
    `ip` no instance has. The first `!launch … spares=N` that records a new spare at such an
    address drops the stale one; any other stays until a deployer removes its key
    (`<ws>/<region>/zab-spare-N`, one whose `instance_id` EC2 no longer has) from the workshop's
    `out/spares.json` on the server, as `zab-admin`, after a backup. Meanwhile `!start spares`
    fails on it (`FAILED: no live instance … has it`), and gives no spare its idle stop: name the
    live spares instead, `!start zab-spare-1 zab-spare-2`.
- **The waker's start-up stays small** (#717). On Nov 1, after a config change, each start of
  the admin server's waker was OOM-killed at its `MemoryMax=512M`, for 90 minutes, with about
  118 opted-in bots after two workshop days. Measured with the new load rig
  (`tests/waker/load_rig.py`, 150 bots of 100 messages of 10,000 characters): 439 MB before, and
  874 MB with the bridge's status messages and their edit histories; 57 to 66 MB after, on
  Python 3.11 to 3.14.
  - **The catch-up fetches only what is new:** nothing when Zulip's registration says a bot's
    mark is its newest message; else from the newest back, 10 messages a request, to the mark or
    to 5 minutes ago, the newest 100 at most. Of each message it keeps only what the waker reads,
    and lets each answer go before the next request.
  - **Never the VM's own bots' messages,** which wake nothing: Zulip returns each with its whole
    edit history, every 10-second version of a status message and its HTML. If Zulip refuses
    the narrow, the waker leaves them out itself.
  - **At most 8 bots at a time** register and catch up, every workshop's together, each turn
    (its registration and catch-up together) for at most 30 s. The journal gives each turn's
    time (`Waker turn of …`) and each workshop's whole start's (`Waker start: N bots caught up
    in …`).
  - **One TLS context per process,** for every Zulip client: httpx built one per client, about
    0.7 MB each, 170 MB for the waker's 118 bots. The bridge and the admin bots share theirs too.
  - **`MemoryMax=512M` stays,** nearly twice the worst start measured: up to about 270 MB, at 340
    bots on Python 3.14, after a long outage in a channel the VMs share, every message of it in
    its last 5 minutes (about 210 MB on the server's Python 3.12). The admin server keeps a 2 GB
    swap file (BOOTSTRAP §3.9).
  - **When nobody's VM wakes:** ORGANIZERS §4.1 and ADMIN §1.8, the waker's journal, Nov 1's
    mitigation and its removal.
  - **A waker that is down is reported:** after 5 minutes, the workshop's bot posts `waker down
    since …` once in its `#<ws>-fleet-alerts`, and `waker back` once it serves again; `!status`
    and the console say so meanwhile. The waker's status file gives each workshop's `ready_at`,
    which moves only once its waker has run a minute, so a waker killed at every start, as on
    Nov 1, shows as down although it rewrites the file at each start (ADMIN §1.8).
  - **A8, on the rig:** the waker stopped until the bots say it is down (in `#zab-dev-alerts` and
    `!status`), then a config change, a busy topic (asides with edit histories) and a DM, and its
    start: it catches up without a failure or an OOM kill, the DM wakes the VM through the
    catch-up, and the bots say it is back.
  - **Upgrade:** a server given Nov 1's mitigation removes its drop-in after the deploy, so that
    the unit's `MemoryMax` holds again (ADMIN §1.8, step 4), and keeps its swap file across
    reboots (BOOTSTRAP §3.9).
- **`!rollout`: the shared Mathlib and idle stop by default** (#704). A rollout that doesn't name
  `lean-shared` or `idle-stop=` applies their defaults. Launch day's rollout is now
  `!rollout v<release> all` (ORGANIZERS §3.5).
  - **The shared Mathlib.** On each VM whose Mathlib isn't shared yet, the rollout does what
    `lean-shared` does, its rollback included. A VM that has it is only probed, with no timing
    build. A VM with no Lean workspace is noted, not failed.
  - **Idle stop at 60 minutes,** last, on each VM whose waker is on and whose timer isn't on
    (ORGANIZERS §4.2: the waker first). The plan names the rows without the waker, with
    `!waker on`, then `!idle-stop 60`. A timer that is on stays as it is. Where the waker is on,
    a timer installed but not enabled is turned on again; where it isn't, a timer that is on is
    a warning in the row's note.
  - **Turned off on purpose.** A VM whose idle stop was turned off by `!idle-stop 0`,
    `idle-stop=0` or `!retire` stays off until an explicit `idle-stop=N` or `!idle-stop N`.
    `--idle-stop 0` records it on the VM, `/etc/zab/idle-stop.off`, and `--idle-stop N` removes
    the record. A VM turned off with 0.2.16 or older has no record, but keeps idle stop's log,
    `/var/log/zab-idle-stop.log`, which the default reads the same way.
  - **Whether a row's waker is on** is read from the waker's config, which `!waker on` and
    `!waker off` write, at plan time and again at apply: a row opted in or out in between makes
    the plan STALE. The VM must also be the instance that the waker names for the row, read
    from cloud-init's `/var/lib/cloud/data/instance-id`. A VM replaced by hand since its
    `!waker on` gets no idle stop, and its note gives `!waker on` first (ORGANIZERS §7.2).
  - **The plan and its dry run show the defaults.** The dry run shows each VM as a new one, with
    every step the defaults may take, and the grammar's usage line names them.
  - **`!adopt-spare`** gives a late joiner's VM the same defaults where the fleet's rollouts
    never named the words, idle stop only after the chain turns the waker on.
  - **`!retire`'s "To put it back in service" line** names `idle-stop=60` where the ledger has
    no minutes, in place of `<minutes>`.
  - **Hand runs:** `push_config.py --lean-shared-default`, `--idle-stop-default MINUTES` and
    `--has-waker SLUG[=INSTANCE]` (`workshop/admin/README.md` §2.4).
  - **Unchanged:** `lean-shared` and `idle-stop=N`, 0 included, keep their meaning, so 0.2.16's
    commands work as before. Until the server runs this release, a rollout has no defaults: add
    `lean-shared idle-stop=60`, as before.
- New admin scenario A23 (#704), the rollout's defaults: on a VM whose idle stop was never set,
  `!waker on`, then a `!rollout` without the words. Its plan passes the defaults, and the VM ends
  with idle stop at 60 and the shared Mathlib. It also checks VERIFY V19: `ubuntu` reads the VM's
  instance ID from `/var/lib/cloud/data/instance-id`, and the probe matches it to the waker's.
- **Nothing to change is a success, not a refusal** (#708). A command whose dry run says that
  everything is already as it asks gets no plan and no approval message. The bot answers with
  one message, marked `☑`: ``☑ **P-76** · `!roster sync`: nothing to change, as its dry run
  says; no plan to approve``, with the dry run under it (ORGANIZERS §2.2).
  - **`!roster sync`** with nothing to change was refused with `❌` before; it now gets `☑`.
  - **`!roster import`** of a CSV that changes no row, such as the same one sent again, posted a
    plan whose apply wrote nothing; it now gets `☑`.
  - **`!provision repos invites-only`** with nothing to change posted a plan whose buttons did
    nothing; it now gets `☑`. That is when it has nothing to invite or withdraw, no acceptance
    or other state to record, and no failure. Its summary line still names the rows whose
    login change is refused, and those not provisioned yet. By hand,
    `provision_repos.py --invites-only --dry-run` then prints `nothing to change: …` and exits 3.
  - **Every other command** posts its plan, as before. A failed dry run and a refusal keep `❌`,
    and so does a check that can't tell: a `!roster sync` whose only news is a row that left,
    whose holdings can't be checked, is refused.
  - **The plan's state is `unchanged`** (`!plan P-76`), and the audit log records `unchanged`,
    never `refused`. The console's audit view shows the new event.
- Admin scenarios: A22's second `!roster sync`, and its sync after `!roster remove`, expect `☑`
  with no plan; A5 adds `!provision repos invites-only all` twice in a row, the second `☑`
  (`test_a5_invites_only_twice`, #708).
- The refusal of a v0.2.4 `admin.toml`, by the loader (`zab.admin.config`) and by
  `render_policy.py`, names CHANGELOG 0.2.5's upgrade note for the migration, where it named ADMIN
  §8.4, whose cutover runbook is gone. Comments and tests that cited that runbook's steps cite
  "ADMIN §8.4 at v0.2.15" or the section that now holds their subject (#720).
- **The SSH rule in one command** (#674, its first part): `workshop/adminserver/ssh-rule.sh`, on
  the deployer's laptop, does what BOOTSTRAP §3.1's refresh block does, and checks the result.
  - **What it checks.** checkip's answer must be one address, with nothing but blanks around
    it. It refuses the home network's address, which `--record-home` keeps in
    `~/.config/zab/homeip` and never prints. It checks that the terminal's agent holds the
    dedicated key alone, and prints the commands that load it when it doesn't. All of that
    comes before any AWS call, and every rule ID before the first revoke.
  - **What it changes.** It revokes every rule for port 22 alone and admits this address's
    `/32`. It then reads the group back, and stops unless 443 and 80 from `0.0.0.0/0` and 22 from
    that `/32` are all there is.
  - **Options.** `--files-host` does the same for the files host; `--close` revokes port 22;
    `--dry-run` changes nothing. There are no built-in values: `--profile`, `--region` and
    `--key` come from flags, or from `~/.config/zab/ssh-rule.conf`, which `--save-defaults`
    writes. With neither, the run stops and says what to run.
  - **It is privileged** (`workshop/adminserver`), so the release's review shows it whole.
  - **Use it** from a release you have signed, once `--save-defaults` and `--record-home` have
    run at home (BOOTSTRAP §3.1). BOOTSTRAP §3.1's block stays, as the fallback.
- **"Start here": the sign-ins first, the repository last, no git terms** (#709, after Harvard's
  workshop). The sandbox's "Start here", which `!provision zulip` posts once, so only
  sandboxes posted after this release get it:
  - **Before you start,** four steps: the workshop's gifts, then signing in to Claude and ChatGPT
    with the accounts that received them; device code sign-in for Codex in ChatGPT's settings,
    under security, named by what it does rather than by today's menu; then one step per agent,
    each as its sign-in goes: Claude's link, then its code **pasted back** into the direct
    message; Codex's link and code, **typed there**, with nothing sent back. Each bot's name is
    the link that opens its direct message. Then: each sign-in waits 10 minutes.
  - **Then** a new topic for the first request, `@claude` or `@codex` for one agent, `!help`,
    and remembering; **your files** last: the repository, the GitHub field of the Zulip profile,
    and the file links, whose host is in code, so that Zulip doesn't link the server's root,
    which answers `Not found`.
  - **Gone:** each topic's branch and merging into main, which an agent does when asked ("use
    what we found in *Line 9*"); the "is not subscribed to this channel" warning, which can't come
    up in the sandbox (the quick-start keeps both); and the repository invitations' timing.
- **A workshop's own gift step** (#709): `gifts_step` in a workshop's entry of `admin.toml`, one
  line of Markdown (ADMIN §2.1), is the first sentence of "Start here"'s step 1 and of the
  sandbox's description; without it, the release's `GIFTS_STEP`, as before. `!provision zulip`
  and `!adopt-spare` pass it to `zulip_provision.py` as `--gifts-step-b64` (a hand run:
  `--gifts-step`), and the workshop's `refserve_url` as `--refserve-url`, whose host "Start
  here" names. **`src/zab/admin/config.py` is on the privileged list (D32):** its diff adds the
  optional key and its rule.
- **The sandbox's description** says the same: the gift step, device code sign-in for Codex, and
  `!login` in a **direct message** to each bot. The next full `!provision zulip` rewrites it in
  every sandbox.
- **The quick-start** (#709): the first paragraph says to ask the agent for one topic's work in
  another, without merging; step 2 names device code sign-in; steps 3 and 4 say **direct
  message** (not in your sandbox), and how each agent's code goes. **ORGANIZERS:** §1.6's
  gift step, §3.8's invitations, and *Press Enter to send* (§1.1) for a new workshop.
- **Admin e2e** (#709): the rig's `zab-admin-e2e` has a `gifts_step`. A9 releases its throwaway
  row's sandbox and reads back "Start here" and the description, word for word against
  `zulip_provision`'s texts, the file host in code and the bot names links to their DMs. Its plan
  carries `--refserve-url` and `--gifts-step-b64`, and shows the step in its dry run. A20's
  `!adopt-spare` carries the same flags.
- **Commands as people type them** (#709; SPEC §4.6), in DMs and topics: the verb in any case
  (`!Login`, from a phone keyboard's capital), and a message that is one code span holding a
  command (`` `!login` ``, which Zulip's paste of the rendered "Start here" gives). What follows
  the verb is kept as typed, and any other message, a prompt that starts with a code span
  included, is unchanged. The code span is one line: a fenced block is never a command.
  - **Which commands:** `!login` and `!login cancel`, the bridge's DM and topic commands, and
    `zab sentinel`'s `!vm` and `!restart`, which the bridge and the sentinel read alike, with the
    router's kind and mention, so that one of them answers (`zab.core.command_text`). A cancel
    is `!login cancel` in any case and spacing, and `!Restart Codex` is `!restart codex`.
  - **In a DM,** a leading mention of the bot is dropped too: a typed one of its kind first
    (#713's `@claude`), then a completed one, so ``@claude `!Login` `` is `!login`. The typed
    mention must come first: `@**Bot** @claude !vm` is no command.
  - **In a topic,** an unmentioned `!Help` is the VM's `!help` (#713's rules), and a multi-party
    topic's context leaves the owner's commands out as the router reads them
    (``@claude `!stop` `` too).
  - **Side questions.** Peer context and `zab history` read a side question (`!btw`, #716) as
    the routers read a command: after the bots' mentions (from `GET users`; `zab history` now
    makes that one read-only request, and falls back to any mention without it) and typed ones,
    so ``` ``!btw …`` ``` and `` ` !btw … ` `` are left out now, and ``@claude `!BTW` what?``
    and `@**Bob** !btw …` (a person's mention) are prompts, kept. Peer context's multi-party
    asides and owner commands read the same address list.
  - **End-to-end scenario 16** (fast): DM `!VM`, `` `!vm` ``, a mention with `!vm` and
    `@claude !VM`, one reply each, the sentinel's; `!Help`, `` `!status` ``, a mention with
    `!STATUS` and ``@Codex `!help` ``, one each; in a session topic, `` `!help` `` and `!Usage`
    unmentioned answered once, and ``@claude `!x` …`` delivered to Claude alone; `!login`
    started and cancelled four ways for each bot, never completed, Codex's reply word for word,
    both agents signed in before and after.
  - **Upgrade.** A VM's next `!rollout` of the release, for the bridge and the sentinel both: the
    rollout's `zab service install` restarts the sentinel on the new code.
- **Codex's `!login` reply** (#709) names the ChatGPT setting as ChatGPT now does (*Enable device
  code sign-in for Codex*, under **Security and login**), and ends "Nothing to send back here:
  I'll answer ✅ when you're done." Claude's still asks for the code pasted back into the DM.
- **The @ rule, per workshop** (#711; Harvard, Oct 31). A participant's bot mentions them when a
  turn fails, needs an approval, or ends after running `mention_after_s` seconds or more (SPEC
  §4.8), so a topic that waits on them after such a turn shows **@** in Zulip's left sidebar.
  - **`mention_after_s`** in a workshop's entry of `admin.toml`, whole seconds from 0 to 86400,
    120 when absent (ADMIN §2.1). At 0, every turn that completes or fails mentions its owner.
    As before, two endings never do: a turn that a bridge restart ended, and a failed sign-in,
    which gets the `!login` guidance instead.
    **`src/zab/admin/config.py` is on the privileged list (D32):** its diff adds the optional key
    and its rule.
  - **`!rollout`** and both `push_config.py` steps of **`!adopt-spare`** pass it to
    `push_config.py` as `--mention-after-s`, which writes `[bridge] mention_after_s` into each
    VM's `config.toml`. The dry run, and so the plan, prints `mention after: 120 s (…)`. A change
    reaches a VM at its next rollout: send the fleet's last `!rollout` again, with its words.
  - **Upgrade order:** deploy this release to the admin server first, then add the key to
    `admin.toml` (ADMIN §2.1). An older release's loader refuses the unknown key, and its bots
    exit at their start.
  - **Hand runs:** `push_config.py --mention-after-s SECONDS`, default 120, with a release only
    (`workshop/admin/README.md` §2.4).
  - **The quick-start's** *Talking to the agents* says it in one line, with 2 minutes; ORGANIZERS
    §1.1 says it for organizers, and §3.8 lists it among what to edit in the quick-start.
  - **Admin e2e:** the rig's `zab-admin-e2e` has `mention_after_s = 90`. A6 finds it on its
    rollout's step, in its dry run and in each VM's `config.toml`; A20 on both of its
    `!adopt-spare`'s `push_config.py` steps.

- **The file server serves share links, and keeps its own copy of each** (#710). A mirror now
  fetches `refs/zab/shares/*` with the turns, and a share, served at `/<repo>/<sha>/…` as a
  snapshot is, comes from the **share store**, `/var/lib/zab-files/shares/<repo>.git`, apart from
  the mirrors: its first request copies it there, only with its repository's GitHub ID (a 503
  otherwise, which `zab share` retries). So a share outlives its VM, the workshop, and its
  repository's deletion or transfer (#714), until it is revoked: when the repository it came
  from, looked up by that ID, has no share ref at its commit, at once through `POST
  /_zab/recheck/<repo>/<sha>` (which `zab share --revoke` sends; each share once every 10 s, 120
  an hour; a 503, never `kept`, when GitHub doesn't say), or within about 65 minutes at the hourly
  check. A repository that is gone revokes nothing. A revoked share is never taken again. A
  deployer lists and revokes shares with `server.py shares [<repo>]` and `server.py unshare
  <repo> <share|all>` (`workshop/files/README.md`, *Share links*). The share store is not backed
  up.
  - **Upgrade:** the files host's update, as for #714 above, in the same run: the unit gains
    `StateDirectory=zab-files`, which its restart creates.
- **`zab share`: a link to one file or folder alone** (#710). On the VM, for the agents, as
  `zab history` is: `zab share PATH…` commits only those paths, as they stand in the topic's
  working tree, with no parent and a random 256-bit nonce in the message, pushes it to
  `refs/zab/shares/<name>` with the deploy key, opens its link once so that the file server
  takes its copy, and prints the link: the file itself for one file, the folder for one folder,
  the share's root otherwise. The rules are a snapshot's (the denylist, 20 MB a file and 50 MB in
  all, no symbolic link, no submodule, nothing outside the repository): a path named that breaks
  one is refused with its reason, and nothing is pushed; inside a folder, such files are left out
  and listed. A share the server doesn't serve is withdrawn, and no link printed. `zab share
  --list` shows the repository's shares; `zab share --revoke LINK|NAME` deletes one's ref on
  GitHub and asks the server to drop it at once. The agents' instructions tell them to use it, to
  say what the link opens, that it lasts until revoked and how to revoke it, and never to offer
  an answer's own link for sharing; the quickstart's *Sharing results* and "Start here" say to
  ask for one. New participant e2e checks in scenario 9.
  - **Rollout:** the release's `!rollout` installs `zab share` and the instructions; it needs the
    files host's update of the entry above, which serves shares.
- **Participants administer their own repository** (#714). `provision_repos.py` invites each
  participant's login to `<org>/<slug>` as an admin, so that they can add collaborators, and
  transfer or delete it. A run raises an existing collaborator with less than admin to admin
  (`collaborator; raised to admin`), and a pending invitation (`pending; raised to admin`);
  `invites-only` does both, and its dry run shows them (`would raise to admin`), with `N raised
  to admin` in its summary line. Only admin counts as done (`collaborator`); an organization
  owner still does. `--no-rebind` still never removes access.
  - **After the release (the organizers):** one `!provision repos invites-only all` per workshop
    raises its participants, who were invited with push until now (ORGANIZERS §3.4).
  - **A new organization's settings** (BOOTSTRAP, *Before you start*, item 2): repository
    deletion and transfer allowed for admins, and visibility change allowed; outside
    collaborators need no setting; on a paid plan, each outside collaborator on a private
    repository takes a seat.
- **`!retire` and `!final-sync` with a repository that's gone** (#714). The sync now gets the
  GitHub token and looks up each row's repository first: one GitHub finds at another owner's is
  gone at once, and a 404 follows the file server's rule. One that
  its participant deleted or transferred is not synced, and its line says `<org>/<slug> no
  longer exists here: the participant deleted or transferred it`; a `!retire` row's cell reads
  `failed: repository gone`, and the note under its table points to `!retire <slug> unsynced`,
  which loses the work that is only on the VM. **A requirement:** the server's GitHub token
  (`secrets/github-token`, BOOTSTRAP §8.1), which `!final-sync` and `!retire` now need as
  `!provision repos` does: their sync fails when it can't be read. A transferred repository keeps its deploy key,
  and GitHub redirects git to its new place, so the VM's pushes would reach the participant's own
  account: the sync doesn't push there.
- **Docs** (#714): the quickstart's *Sharing results* says that the repository is the
  participant's, and what deleting or transferring it during the workshop stops; ORGANIZERS §4.3,
  what a participant's admin can break and its repair; ORGANIZERS §5.9, *When a participant asks
  for their data to be deleted*, every copy and who removes it.
- **The docs, for a public reader** (#691's docs pass: #697, #698, #699, #700, #701, #702): the
  README's entry points and the workshop's visuals, SPEC and DECISIONS, BOOTSTRAP, ADMIN,
  ORGANIZERS, and the admin, admin server, AMI, AWS, files and waker READMEs. Nothing that runs
  changes: outside the docs, #699 changes one docstring line in each of `src/zab/admin/pages.py`
  and `workshop/admin/status.py`, and #700 the comments of `admin.example.toml`.
- **Tests and CI:** the render tests bound how their CPU grows, not how long it takes (#707,
  #734); the fork tests wait for what they check and for quiet at teardown (#747, #751, #752);
  a second `!btw` is tested only once the first one's turn runs (#748, #750);
  `actions/setup-python` 7.1.0 (#718); the workflows on Ubuntu 24.04, with a lookalike test that
  also works on 26.04 (#719, also in 0.2.16).

## 0.2.16 — 2026-11-02

0.2.16 is 0.2.15 with #754 (PR #755): the bots edit their messages far less, and never more than
20 times each. Zulip Cloud's guidance is to edit a message only when something changes in an
important way, about once a minute at most: a message's edit history keeps every earlier version.
At 0.2.15, a running turn's status message was edited every 10 s, since its elapsed time changed
its text each time, so a three-hour turn edited it about 1,080 times. Nothing else changes but
two CI changes, which change nothing that ships: the workflows run on Ubuntu 24.04, and one test
also works on 26.04.

**Upgrade notes.** The role's policy, the server's units, `admin.toml`'s format and the release
paths are unchanged, and the files host needs no update. The admin bots' progress message changes
with the server's deploy, the bridge's status messages at each VM's `!rollout`. A configuration
that sets `status_edit_interval_s` below 60 no longer loads (below).

**Status messages** (#754; SPEC §4.9, D41)

- **The status message** shows when the turn started, as a Zulip time, instead of the elapsed
  time, and a running step no longer shows its own time; the summary keeps the turn's duration.
  Its actions, plan and notes are refreshed only when they changed: once as soon as they first
  do, from a minute into the turn (looking every 30 s), then at most every
  `status_edit_interval_s`, now 300 s by default. It is also edited when the turn's model
  becomes known, when an approval is requested or answered, when the turn is stopping or its
  backend reconnects, and with the summary.
- **Bounds on every message**, whatever edits it: two edits at least 60 s apart, and 20 edits at
  most. The turn's summary and the answer on an approval request come at once; an edit within its
  minute waits, merged with any later one; a summary that fails is tried again once a minute at
  most. After 19 edits the message says that updates are paused
  and that `!status` shows the turn's progress, and only the summary follows; a summary that can't
  be made by an edit is posted as a new status message.
- **The admin bots' progress message** shows the step and the output's last line, no longer the
  time so far, and is edited only when they change, at most once a minute and 19 times at most;
  the last says that the progress is paused, and the result, with the apply's duration, is
  still posted.
- **Operators:** `status_edit_interval_s` must now be at least 60: a configuration that sets it
  lower no longer loads (`bridge.status_edit_interval_s: must be at least 60`). Change it, or
  remove it for the default of 300. The workshop's `config.toml` (`push_config.py`) doesn't set
  it.

**Docs**

- SPEC §4.9 (the status message, and its new *Status edits* item), §4.10, the sample config and
  B.2; DECISIONS D41, with D6's 10 s marked superseded; ADMIN §2.4 and ORGANIZERS' progress
  message. ORGANIZERS' examples roll out `v0.2.16`.

**Known limits**

- 0.2.14's known limits (below) still hold.

## 0.2.15 — 2026-10-29

0.2.15 is 0.2.14 with #692: the template of the participants' repositories, and the GitHub
description each new one gets, name no event and no date, and the template says that Sage and
Magma are available where the image has them.

**Upgrade notes.** Nothing changes on the VMs but the version, and the files host needs no
update. A repository that `!provision repos` makes after the server's deploy starts from the new
template, with the new description; one made before keeps both.

**For participants' repositories**

- **The workshop repository's template** (#692; `workshop/template`, from which the server's
  `!provision repos` seeds each new participant repository). Its README names no event and no
  date, where it read "coding agents for number theorists, Oct 9–10, 2026" for every workshop,
  and neither does the GitHub description that `!provision repos` gives a new repository, now
  "Workshop repository" (it added "(coding agents for number theorists, Oct 2026)").
  Its `AGENTS.md` said that Sage and Magma "are installed too"; both are optional image
  components, so it now says they are available where the image has them, and that `!tools` lists
  what is installed. Repositories already made keep their text and their description.

**Docs**

- ORGANIZERS' examples roll out `v0.2.15`.

**Known limits**

- 0.2.14's known limits (below) still hold.

## 0.2.14 — 2026-10-28

0.2.14 is 0.2.13 with #687: in a participant's own sandbox, a new topic without a mention talks
to both agents.

**Upgrade notes.** The waker's change, and a new sandbox's "Start here", reach the fleet with the
admin server's deploy; the bridge's, at each VM's `!rollout`. Until a VM's rollout, its bridge
answers a new topic's message without a mention with neither bot, though the waker gives that
message both bots' ⏰s and starts the VM: roll out soon after the deploy. The files host needs no
update.

**For participants' VMs**

- **A new topic without a mention goes to both agents** (#687; SPEC §4.5, "A new topic without a
  mention"). In a channel with one human, the participant's sandbox, a new topic's first message
  needs no mention: each of the VM's bots answers it, as if it mentioned both, and its follow-ups go
  to both until a message mentions just one. A mention still talks to the agents it names. Commands
  count too: an unmentioned `!help` as a new topic's first message gets both bots' help, and the
  next message without a mention starts both sessions. A bot whose agent is known to be signed out
  stays out, silently, unless neither is signed in (then both answer, with their sign-in hint):
  Codex asks its daemon (`account/read`), Claude reads its last `claude auth status` (so a Claude
  not signed in may still answer, with its sign-in message), and unknown counts as signed in.
  Unchanged: multi-party channels (a mention for every prompt), topics with a session (whoever was
  last mentioned answers), a `!fork`'s topic, DMs, asides, other people's and bots' messages,
  `multi_party = false`.
- **Wording:** the session card says "Write in this topic to continue (mention me if others are
  in the channel)", `!help` and the DM hint say a new topic talks to both agents, and so do the
  participants' quick-start, the organizers' guide and a new sandbox's "Start here".

**The admin server**

- **The waker** gives a ⏰ from each bot that allows the sender on a channel message whose topic
  has no earlier mention of the VM's bots, no longer from the first configured bot alone (SPEC
  §13.4.2). A lookup that fails or times out still gives one ⏰, from the first bot. The
  waker cannot see sign-in, multi-party channels or a `!fork`'s topic: there, it still gives
  both ⏰s.
- **The waker's change reaches the fleet when the server is deployed,** not at a VM's
  `!rollout`: the fleet's waker is the admin server's. So does a new sandbox's "Start here",
  which the server's `!provision zulip` posts (`workshop/admin/zulip_provision.py`).

**Docs**

- `workshop/waker/README.md` states the waker's rule for a new topic (#687).
- ORGANIZERS' examples roll out `v0.2.14`.

**Known limits**

- Only a channel with one person in it, the VM's owner, gets the new default. In a channel with
  another person in it, with membership the bridge couldn't read, or with `multi_party` off
  (`!rollout … multi-party=off`), a new topic needs a mention, as before. The bridge counts the
  channel's subscribers who are people with active accounts, and reads them again on Zulip's
  subscription events and at most 3 minutes after it last did (SPEC §4.5).
- Which agent is signed out: Codex's bridge asks its daemon (`account/read`), waiting for it to
  connect until 15 seconds after the bridge's start (a wake, a restart), and 1 second otherwise;
  no answer in time counts as signed in. For Claude, the bridge has the last `claude auth status`
  it ran, for a `!vm`, `!status` or `!login` sent to that bot (never the admin bot's `!status`,
  which runs a doctor of its own), and believes a "not signed in" for 10 minutes. A Claude not
  asked since its bridge started counts as signed in: it takes part, and its turn fails with its
  usual sign-in message.
- A command sent as a new topic's first message without a mention goes to both bots, as if it
  mentioned both: `!help` is answered twice, and `!stop` gets
  `No session here; use !help or mention me with a prompt.` from each. In the empty topic
  (*general chat*) of a channel with one person in it, the first message without a mention gets
  each bot's one-time reply asking for a named topic, as a mention there does (SPEC §4.5 rule
  7.1); 0.2.13 ignored it.
- The waker can't see sign-in, a channel's people or a `!fork`'s topic: there, a message without
  a mention, in a topic where the owner's earlier messages mention neither of the VM's bots,
  still gets both bots' ⏰s, though one bot or none answers it. A mention further back than the
  owner's last 100 messages in the topic counts as none.
- A sandbox made before the server's deploy keeps its "Start here", which says to mention a bot:
  that still works.
- 0.2.13's known limits (below) still hold.

## 0.2.13 — 2026-10-28

0.2.12 was prepared on Oct 27 (#681) but never tagged, so 0.2.13 ships its changes (#673, #677,
#679) and #683's. There is no 0.2.12 release.

**Upgrade notes.** The waker's change reaches the fleet with the admin server's deploy, and the
server's release gains the two modules it now imports (below). The VMs get the bridge and the
agents' instructions at their next `!rollout`, which writes the instructions between the
`zab:managed` markers and keeps the participant's own section below them. No unit is new, the
role's policy and `admin.toml`'s format are unchanged, and the files host needs no update.

**The admin server**

- **A ⏰ from each bot that will answer** (#679, #683; SPEC §13.4.2). A message to both
  Claude and Codex that woke a stopped VM got its ⏰ from Codex alone, although both bots' bridges
  answer it with their 👀. And in the usual case after idle stop, the owner talked to Claude in a
  topic, the VM stopped, and the owner wrote there again without a mention: Claude answered, but
  the ⏰ came from Codex, the first configured bot. Now each owner message in a channel that waited
  for the wake gets a ⏰ from each bot that will answer it, as the bridge routes it (SPEC §4.5), if
  that bot allows the sender, in the configured order (Codex first):
  - **a message that mentions the VM's bots:** from each of them (#679);
  - **a follow-up without a mention:** from each bot that its topic last addressed, those of the
    owner's latest earlier message there that mentions either of the VM's bots, read as the bridge
    reads a mention (outside code, not escaped, not an aside): Claude alone after a mention of
    Claude, both after a mention of both (#683). That message is the latest such mention among the
    messages that waited for this wake, which wins, or else one from before them, which the waker
    reads in the topic's history after the start request. One request per topic, as a bot of the
    VM, of the owner's 100 earlier messages there at most, for 10 topics per wake at most, after
    one `users/me` per bot, all within 5 seconds; the start never waits for it. Only the owner's
    own messages count, never a bot's;
  - **the fallback,** with no mention found (in a new topic, say, or past those 10 topics), or if
    a request fails or runs out of time: one ⏰, from the first bot, in configured order, that saw
    the message and allows the sender. A failure is logged by Zulip's error code or the
    exception's class alone, and nothing read is kept.

  DMs still get one "⏳ Starting your VM" notice per wake, and a copy that arrives late still adds
  no ⏰: the memory of acknowledged messages is per message, so no bot adds a second. A message
  first seen after the start request gets no ⏰: the bridge's 👀 answers it, once the VM is up. The
  bridge's reading of a mention, and its code protection, move to two small modules that the
  waker imports, `zab.core.addressing` and `zab.render.code`. The server's release paths gain them
  (`workshop/adminserver/release-paths`), so the release review shows them whole. The fleet's
  waker is the admin server's: the change reaches the fleet when the server is deployed, not at a
  VM's `!rollout`.

**For participants' VMs**

- **The bridge's own messages say so** (#677; SPEC §4.5, §4.9, B.4). On Oct 27 a Claude bot
  posted `Permission denied for: Bash(cd …/search && pkill -f…)` as plain text under its own
  name, where it reads as Claude's own words, which would confuse someone who has never worked
  with Claude Code. A message from the bridge, or from the program the agent
  runs in, now starts `⚠️ **Bridge** (not Claude):` (or `(not Codex):`) for a warning or an error,
  and `🔧 **Bridge** (not …):` for information. Marked: each backend notice; a failed session
  operation; the recovery line under held messages; an answer whose delivery is pending or that
  couldn't be formatted; a missing diff; a rejected attachment; `!fork`'s failures and refusals; a
  failed session creation; the one-time replies to a plain mention in a public channel or an empty
  topic; an expired message, and the catch-up's "arrived while your VM was off"; and, inside an
  answer, a failed turn's error, the sign-in guidance, "No stop confirmation after 30 seconds",
  recovery's "The stored turn is no longer active.", a lost steer and a stopped background job. Not
  marked: the replies to `!` commands, the card, the status message, the ⏳ waiting line, approvals,
  the diff message, the `@user` ping, the `⑂` fork lines and the sentinel's DMs, which are plainly
  the bridge's already. Peer context leaves the marked messages out, as it does the other control
  lines. Text from elsewhere is redacted, its NULs dropped first, before a marker or a prefix goes
  in front of it (#678).
- **A command that Claude Code blocks is explained plainly** (#677; SPEC §9.4). One message per
  result: ``⚠️ **Bridge** (not Claude): Claude Code, the program Claude runs in, blocked this
  command under its safety rules. It needed approval, which can't be given from Zulip, so it did
  not run. Claude was told and can carry on.``, then a line for each blocked call, its command's
  start (at most 120 characters) or `Tool(title)` for another tool, with Claude Code's reason
  under it when the call's result gives one: the two lines after `What required approval:`, on one
  line, cut at 300 characters and then back to the end of its last whole sentence. Several
  denials make one message, `these 2 commands` (or `actions`). The command and the reason are
  code, so a `*` or a `$` in them stays as it is.
- **Codex's and Claude Code's other notices name who speaks** (#677; SPEC §8.5): a request zab
  doesn't support, such as `item/tool/requestUserInput`, is declined with
  ``🔧 **Bridge** (not Codex): Codex asked for something the bridge can't do from Zulip (…), so
  the bridge declined it. Codex was told and can carry on.``, now as information, since nothing
  failed; an error outside a turn reads ``⚠️ **Bridge** (not Codex): Codex reported an error
  outside a turn: …``; Claude Code's notices of an API key used instead of a Claude account
  sign-in, and of a third-party provider, name Claude Code.
- **The agents write times as Zulip times** (#673; SPEC §4.9, §11.1, §11.3). A Claude answer
  said "The job started at 01:08:38", in UTC with no zone, and quoted epoch seconds. The agents'
  instructions now ask for Zulip's `<time:2026-10-27T01:08:38Z>`, in UTC and
  not in backticks, which each reader sees in their own time zone; never a bare clock time, no
  epoch seconds in prose, durations as before (`3 min 0 s`), and times inside quoted logs,
  command output or code exactly as they are. The bridge passes such a time through whole: the
  link rewriter never reads a file reference inside one, and a status note cut to fit is cut
  before one, never inside it. The instructions reach a VM at its next `!rollout`.

**Docs**

- The participants' quickstart, *Talking to the agents* (#677): messages starting ⚠️ Bridge or
  🔧 Bridge come from the bridge or from the program the agent runs in, not from the agent. *Your
  VM sleeps when idle* (#679, #683): in a channel, each bot that will answer reacts with ⏰: each
  bot you mention, or, if you mention none, the bots you last mentioned in that topic (one bot in
  a new topic).
- ORGANIZERS §4.2 and `workshop/waker/README.md` state the waker's rule (#679, #683; SPEC
  §13.4.2). ADMIN §1.6 names the two modules that the waker adds to the server's release.
- ORGANIZERS' examples roll out `v0.2.13`.

**Known limits**

- A Claude turn that is steered into several loops, each ending in its own result, posts one
  denial message per loop, each with that loop's new denials, rather than one for the turn
  (#678).
- An agent can write the Bridge marker in its own answer, and nothing stops it: the marker tells
  the bridge's messages apart, it doesn't authenticate them (#678).
- Claude Code's reason is its own text, from the denied call's result; a denial without one,
  such as a `dontAsk` one, shows no reason line.
- A single line longer than a whole Zulip message part, about 9,800 characters, is cut at fixed
  offsets, and that cut can split a Zulip time, as it can a link or bold text (#676).
- The waker can't see a channel's people: in a channel with another person in it, where the
  bridge answers only a mention (SPEC §4.5, "Multi-party channels"), a follow-up without a
  mention still wakes the VM and gets the ⏰ of the bots its topic last addressed, though no bot
  answers it (#683).
- The waker can't see sessions: the fallback's one ⏰ comes from the first configured bot that
  allows the sender, whichever bot then answers (#679, #683).
- The waker reads mentions of the VM's own two bots alone, while the bridge's record follows a
  mention of any bot. After an owner message that mentions only another bot, the waker looks
  past it, to an older mention of the VM's bots or else the fallback; the bridge answers no
  follow-up without a mention, unless that message starts with another participant's
  `Claude · …` or `Codex · …`, which the bridge reads as the owner's own bot of that kind (with
  `multi_party` on, the default), and that bot answers (SPEC §4.5, "Mention detection"; #683).
- 0.2.11's known limits (below) still hold.

## 0.2.11 — 2026-10-27

0.2.11's admin bots take any run of spaces after their mention (#650), and their notes show in
italics (#651). On the VMs, the status message shows a ✅ once the agent has read a message sent
during its turn, the running step's time and the last three notes (#654); the agents'
instructions tell them to answer such a message at once, to check a long job every 30–50 seconds
with a note after each check, and to give thinking work, never a long computation, to a
background sub-agent (#653); and the Codex daemon may hold 65536 open files (#664).

**Upgrade notes.** The role's policy, the server's units and `admin.toml` are unchanged, and the
files host needs no update. The VMs change only at their next `!rollout`, which gives a running
Codex daemon its new open-file limit without restarting it.

**The admin server**

- **The admin bots take more than one space after their mention** (#650; ADMIN §2.2,
  ORGANIZERS §2.1). Zulip's autocomplete ends a mention with a space, and a sender who typed
  another got ``❌ put one space between the mention and the command``, although the message
  showed one. Any run of spaces, no-break spaces and tabs between the mention and the `!` now
  reads as one space. A mention glued to its command still gets a hint,
  ``❌ put a space between the mention and the command``, and any other white-space character
  there (U+3000, U+2028, …), which got no answer, gets
  ``❌ use plain spaces between the mention and the command``. An invisible character that
  isn't white space, such as U+200B, still leaves the message talk, with no answer. A human
  stranger's command after a no-break space, a tab or other white space now gets the 🚫
  refusal, as any of their commands does, where it got the ⚠ warning in a channel, or nothing
  in a DM; a participant bot's message still gets the warning.

- **The admin bots' notes show in italics** (#651; ORGANIZERS §2.2, §2.4, §5.1). Zulip has no
  `_…_` emphasis, so `!status all` ended with `_Retired, so left out: …._`, underscores and
  all, and so did the notes under a plan, a status or a result cut to fit, and under a long
  output. They are written `*…*` now, which Zulip shows in italics. A test fails on any `_…_`
  phrase, or `__…__` one but a dunder name, in a Python string literal of `src/zab` or
  `workshop/` (`lean-project` included), docstrings and the patterns given to `re` aside.

**For participants' VMs**

- **A message sent during a turn is marked read** (#654; SPEC §4.7, §7.3). Beside ↪️ (written
  into the running turn), the bot now reacts ✅ once the agent has taken the message in, at its
  next step: Codex's item for the steer, Claude's echo of it. Both come after the tool call that
  runs, so a long command delays the mark, as it delays the reading.
- **The status message shows more of what the agent is doing** (#654; SPEC §4.9, B.2): a step
  still running shows its time so far (`⏳ python3 run.py · 3m 20s`); the agent's last three
  notes, newest last, instead of only the latest; each note on one line, cut after a word with
  `…`, never mid-word. Nothing changes in how a turn ends or in its answer.
- **Secrets are redacted before text is put on one line or cut** (#658, #661; SPEC
  §11.6): the status message's notes and action titles (Claude's and Codex's), an approval's
  command and diff, a failed turn's error, the `!attach` listing's titles and previews, Claude's
  error and exit messages, and the `!login` failure DM. A zuliprc `key=…` is matched as a whole
  line, so a title joined onto one line, or cut through the key, showed it. And that line now
  ends wherever `str.splitlines` ends one (`\r`, U+2028, …), not only at `\n`: in v0.2.10,
  Claude's exit message showed whole a key line that followed a progress `\r`.
- **The agents stay visible and responsive during a turn** (#653; SPEC §8.4–§8.5, §9.4, §9.7,
  B.2). The agents' instructions, which both agents read and each rollout installs, gain three
  parts:
  - *During a turn: stay visible and responsive.* Until the final reply, the status message is
    all the participant sees: one short sentence before a step of more than about 10 seconds,
    and a note at least once a minute while waiting. A message sent during the turn is answered
    at once, in a sentence or two, and repeated in the final reply if it still matters, since
    the notes are gone once the turn ends. No call blocks for more than about 50 seconds, since
    the message waits for the current call; one that can't be put in the background, such as
    the first Lean call after a start, is announced.
  - *Long-running commands.* Anything longer than about 50 seconds runs between calls, checked
    every 30–50 seconds in calls of at most 50 seconds, with a progress note after each check:
    Claude's in the background with a log, in bounded loops (`seq 5` × `sleep 10`, where it was
    `seq 8` × `sleep 30`); Codex's started with `exec_command`, its output also in a log through
    `tee`, and checked with `write_stdin`, since a `&` or `nohup` job dies with its call.
  - *Sub-agents,* new: thinking work (a literature search, a proof attempt, an independent
    check), never a long computation, may go to a background sub-agent, one at a time: Claude's
    Agent tool in the background, Codex's `spawn_agent`, then `wait_agent` for at most 50
    seconds a call. It logs its progress to a file of its own, read at each check. The turn
    doesn't end while one runs; when it must, the agent stops it first (Codex:
    `interrupt_agent`) and says what it had found, and after a `!stop` it stops any Codex
    sub-agent left running. Sub-agents use the plan's limits faster (`!usage`).

  The live checks, for both agents, are in DECISIONS' verification log: #653's, of earlier
  wordings, on 2026-10-25; on 2026-10-26, the `!stop` check and #659's sanity check of three
  later ones, the shipped wording among them.
- **The Codex daemon may hold 65536 open files** (#664; SPEC §13.3). Each Codex thread it
  has loaded keeps a `lean-lsp-mcp` child (#632), and the default limit of 1024 was reached:
  on a test VM, 967 files a minute after boot, and a shell failed with "No file
  descriptors available". `codex-app-server.service` now sets `LimitNOFILE=65536`, kept
  within the user manager's hard limit. The rollout gives a running daemon the new limit at
  once with `prlimit`, without restarting it, so no Codex turn is cut; where `prlimit` fails,
  the VM's row says in a note that the limit applies at the daemon's next start. The bridge's
  unit is unchanged.

**Docs**

- The participants' quickstart, *Talking to the agents* (#654): you can write while an agent
  works; it reads the message at its next step, usually within a minute, ✅ shows that it has,
  and it replies in its status message; `!stop` interrupts it instead.
- ORGANIZERS' examples roll out `v0.2.11`.

**Known limits**

- A message sent while a Claude background sub-agent runs, after Claude's turn has reported its
  result, is held (⏳) until the sub-agent ends, since zab closes the turn's input at its first
  result; and a Codex sub-agent's answer is lost if its parent's turn ends first. The
  instructions tell both agents not to end a turn while a sub-agent runs, and to stop it first,
  saying what it had found, when the turn must end; `!stop` ends a turn, not a Codex sub-agent
  (#655).
- A bridge restart during a turn forgets the messages awaiting their ✅: they get none, though
  the agent reads them.
- Claude may skip the note a minute while it waits on a background sub-agent: the rule is the
  instructions', not the bridge's. In one check of the shipped wording, Claude went 130 seconds
  without a note, with a sub-agent doing thinking work; Codex, in the same check, went 53 seconds
  at most. At an earlier wording, Claude's notes kept within the minute with a background command
  (57 seconds at most); Claude with a background command hasn't been measured on the shipped
  wording. The running step's time (#654) still shows that the turn is alive (DECISIONS,
  2026-10-25 and 2026-10-26; #668).

## 0.2.10 — 2026-10-26

0.2.10 includes 0.2.9 and 0.2.8 (their sections, below), which had no deployment of their own.
New in 0.2.10: a workshop's participants' channel and the roster from its members (`!roster
sync`, with `!roster remove`, `restore` and `rename`: #627), `!provision zulip` without Zulip
invitations (#628), the sentinel's health in `zab doctor`, `!status` and the console (#588),
Codex's idle Lean servers stopped (#249), the image's Magma licence setup as the deployer's
script (#595), and `zab init --profile personal` (#619).

**Upgrade notes** (from 0.2.7 or 0.2.8):

- **The role's policy changes** (0.2.9's volume statements, for `!grow-disk` and the volumes'
  sizes): render it with the new release and apply it before the deploy, as BOOTSTRAP §6.5's
  step 3 applies a new render, the new second policy attached first, then the first replaced.
  Without them, the release prices every volume at 200 GB and refuses every `!grow-disk` at its
  dry run. `!grow-disk` also refuses a VM whose root volume lacks one of the scope tags.
- **`admin.toml`:** a workshop's entry may take one more key, `channel` (#627); the loader
  accepts every file 0.2.7's accepts. No server unit is new, and Caddy's configuration is
  unchanged.
- **The VMs** change only at their next `!rollout`, which installs the sentinel
  (`zab-sentinel.service`, a user unit of `agent`). The bridge's database gains a column,
  `sessions.parent_session_id`, at its first start; `user_version` stays 1, so an older zab still
  opens it after a rollback.
- **The files host** needs no update. **The next machine image** names the licence script with
  `--magma-licence-setup` (below); images already built are unchanged.

**The admin server**

- **A workshop's participants' channel** (#627: #638; NEW-WORKSHOP). `!new-workshop …
  channel="<name>"` records, in the workshop's `admin.toml` entry, the ID of the private channel
  whose subscribers will be its roster: `channel`, optional, which the loader
  (`zab.admin.config`, privileged) refuses when another workshop, a bot's command channel or an
  alerts channel has it. The channel is adopted when `zab-provisioner` is subscribed to it;
  refused, with what to do, when the provisioner sees it without being in it; and otherwise
  made, private with shared history, for the organizers and the provisioner, before anything
  else the apply makes in Zulip. A channel `admin.toml` binds already (a bot's,
  an alerts channel, another workshop's), or one named like a workshop's `#…-organizers` or
  `#…-fleet-alerts`, is never adopted: the plan says so. The name is the one value in quotes,
  straight or a phone's curly ones, and goes to `new_workshop.py` percent-encoded. The config
  helper (`zab.admin.confighelper`, privileged) takes the new key.
- **`!roster sync`: the roster from the workshop's channel** (#627: #641; ADMIN §3.1a,
  ORGANIZERS §3.1). Each active human subscriber of the channel gets a row, linked by Zulip user
  ID from the start, organizers included, never the provisioner's own account. Its slug is made
  from the Zulip name (folded to ASCII, cut to 32 characters, `p-<user ID>` when nothing is
  left), unique on the server for its whole life (`-2`, `-3`, …). A row is matched by its ID (a
  legacy one by its e-mail), and only its
  name is refreshed. Someone who left the channel, or was deactivated, loses the row only if
  nothing is provisioned for it (no VM, bots, sandbox or repository), and is otherwise reported
  and left for `!retire`. The plan is hashed on its whole dry run, which lists every change, one
  line each, and the apply writes only the approved changes. A sync with nothing to change is
  refused, saying so, and a public channel is warned about at every sync. A new row whose
  address the scripts refuse (an apostrophe) gets a placeholder address, and is linked by its ID.
  New script `workshop/admin/roster_sync.py`, in the release paths and the selfcheck's scripts
  (`workshop/adminserver/release-paths` and `zab.admin.checks`, both privileged: one line each).
- **`!roster remove`, `!roster restore`, `!roster rename`** (#627: #641). `remove` excludes a row
  (its `excluded` cell): no sync adds it again, `all` leaves it out of every verb, and a command
  that names it is refused; `restore` brings it back; `rename` changes a slug under the sync's
  rules. `remove` and `rename` are refused once anything is provisioned for the row.
  `!roster show` shows each row's `name` (else its first and last names) and marks the excluded
  ones.
- **Rows linked by Zulip ID, downstream** (#627: #641). `!provision zulip` (`--no-rebind`)
  matches a row whose e-mail binds nobody, a placeholder address included, by its recorded ID when
  that is an active human's; git's `user.name` on a VM is the row's `name`, else its first and
  last names, else its slug.
- **The plan's hash holds no Zulip lookup** (#589: #641): ADMIN §2.5 now says that
  `!roster import`'s own re-check at apply refuses a join since the plan, and the unused
  `Live.zulip` is gone.
- **`!provision zulip` sends no Zulip invitations: the organizers invite in Zulip** (#628: #636;
  it supersedes #610 and #322). The organization lets only administrators invite,
  and `zab-provisioner` is a Moderator, so Zulip refused its invitations
  (`Insufficient permission`). `zulip_provision.py` now neither sends nor reads one. A row whose
  address matches no Zulip user that the provisioner can see reads `not on Zulip` under
  `invite`, where `sent`, `pending` or `would send` stood, in the plan's dry run and in the result
  alike, with one line under the table that tells the organizers to invite that address in
  Zulip. It is not a failure: a later `!provision zulip` binds the participant once they have
  joined, and the roster's `zulip_invite` gets no `sent …` any more. ORGANIZERS §1.5, new, says
  how to invite: by e-mail in Zulip, with the participants' channel ticked (never the organizers
  or alerts channel), and revoking the invitation to an address that someone replaced.
  `!roster import` still revokes, at its apply, an open invitation to a corrected address that
  the provisioner sent before 0.2.10. The participants' quick start, their bots' `!restart`
  failures and `zab preflight`'s failure line send them to their workshop's channel instead of
  `#help`.
- **The sentinel's health** (#588: #642; SPEC §13.1, ADMIN §4.1). `zab doctor` gains a
  `<bot>:sentinel` check for each bot where `zab.service` is installed: `zab-sentinel.service`
  installed and active, and the bot's mark from this boot and fresh. Anything else is a warning,
  never a failure: DM `!restart` is then unavailable, and the bridge answers DM `!vm` itself
  (`unknown` when the doctor can't reach the user's systemd). `status.py` shows it in a
  `sentinel` column and its JSON (`ok`, `down`, `stale, no mark`, …; `?` from an older zab), and
  so `!status` (a line for one VM, a flag for each of several whose sentinel isn't `ok`) and the
  console (a column and a row), and ORGANIZERS §3.6 and §4.1 say what to do. It comes with the
  doctor's read, which idle stop doesn't count. With it, two small sentinel replies: the
  organizers' hold refuses `!restart codex` in words about Codex, not the bridge; and a `!vm`
  report that Zulip refuses for good says so ("⚠️ Zulip refused the VM report (…)"), not that
  the report failed.

**The machine image**

- **The AMI build's Magma licence setup is the deployer's script** (#593: #595; DECISIONS D39,
  `workshop/ami/README.md`). `build_ami.py --magma-licence-setup SCRIPT`
  (`build.sh`'s `MAGMA_LICENCE_SETUP`), optional with `--magma-dir` and `--magma-passfile`,
  replaces the build's earlier licence option. Beyond its `#!` line the build doesn't read the
  script: it installs it root-only and runs it as root at every boot through
  `magma-licence.service`, before logins and user services, which wait for it two and a half
  minutes at most. The smoke test checks that Magma computes `print 2+2`, before and after a
  reboot, and that the unit is active where the image has it. A failed tool check's reason and
  last lines, in the build log and the smoke output, hold no hardware address. **This changes
  the next image, not the VMs:** an image already built keeps what it has, and a build command
  that names the old option now stops before it creates anything.
  - Build the next image with `--smoke-warm`: in one smoke build, Lean's import timed out on a
    cold disk; after the VM's reboot it took 107 s.

**For participants' VMs**

- **Codex's idle Lean servers are stopped** (#249: #635; SPEC §7.12). The Codex app-server keeps
  one `lean-lsp-mcp` per loaded thread, and each keeps its Lean servers (`lake serve`,
  `lean --server`, a `lean --worker` per open file, about 1.3 GB of anonymous memory with
  Mathlib) until the daemon restarts. The bridge now stops a server once it has been idle for
  `[lean] reap_idle_minutes` (default 30; 0 turns it off), in any directory, `~/lean/workspace`
  included: the same processes, gaining at every pass less than 0.04 s of CPU a minute per
  process (at least 0.1 s). Idle trees gain about 0.01 s a minute per process, and a first check
  of a file about 20 s. That thread's `lean-lsp-mcp` stays, and its next Lean call starts a fresh
  server (DECISIONS, 2026-10-25). It never touches
  `lean-lsp-mcp`, `lake build`, `lake env lean`, anything under Claude, or another user's
  processes; it checks each PID's start time through a pidfd before SIGTERM, and again before
  SIGKILL 5 s later. Each stop is one `lean_reaped` line in the log: the PIDs, the directory, and
  the memory freed. `push_config` leaves the key out: the default is the workshop's value.
  - The agent instructions' "Mind the memory" says so, and drops the agents' own procedure for
    stopping servers, which covered only the topic's worktree and not `~/lean/workspace`. The
    quickstart's `!restart codex` line and ORGANIZERS' "A VM is slow" row say it too.
- **A `!fork` held back by a reopen** (#591: #634). A `!fork` waiting for its session to reopen
  (⏳) is handled when the reopen ends, as a new `!fork` would be, also when that reopen finds the
  session's last answer still undelivered (as when a card comes back to a private channel), or
  finds its Claude turn still running though the agent's snapshot no longer reports it. Such a
  fork waited for the agent's next reconnect.
- **`zab doctor`'s sentinel check** (#588: #642): above, *The sentinel's health*.
- **`!usage` no longer shows old Claude limits as current** (#647: #648; SPEC §4.6). Claude
  reports its account limits only during a turn, and `!usage` showed the last report whatever its
  age: a week-old 91%, with reset times in the past. A window whose reset time has passed now
  shows no bar and no percentage, but "unknown until the next Claude turn" and "reset at `<time>`".
  The limits table has its own line, "Account limits · as of `<time>`", the time the report was
  stored, apart from "This session · as of". The usage file is unchanged: it always recorded
  that time. Codex reads its limits for each `!usage`, so its figures were current; a reset that
  has passed there reads "unknown; try !usage again".
- The agents' instructions (#622: #623): a VM's list of its software nested too deeply to parse
  is now reported as `not JSON: nested too deeply` in the managed block. Python 3.14's own
  message gives the stack it used, which differs from run to run, so a second rollout with the
  same list changed the block.

**For your own machines**

- **`zab init --profile personal`** (#593: #619; SPEC §5.3). The profile for your
  own machines, still the default, is renamed from `drew` to `personal`, so that the public tool
  doesn't name a person. `--profile drew` still works as an alias: it writes the same config as
  `personal`, byte for byte. Nothing else changes. The profile's name was never written to the
  config, so existing configs load and behave as before.
- **`python -m zab.commands.init`** (and `python -m zab.commands.doctor`) passes its arguments,
  as `zab init` and `zab doctor` always did; it crashed before (#621: #633). SPEC §5.3 says what
  `zab init` writes for Claude: one account, `main`, the CLI's default directory `~/.claude`,
  without asking, when it adds a Claude bot to a config without a `[backends.claude]` table;
  with the personal profile, an existing table is left as it is.

**Docs and publication** (#593)

- The license's holder is Andrew V. Sutherland, in `LICENSE` and `workshop/files/LICENSE`, now
  the same file byte for byte (#620).
- `SECURITY.md` (#620): report a vulnerability privately, with the *Report a vulnerability*
  button of the repository's *Security* tab, never in a public issue or pull request.
- `CONTRIBUTING.md` (#620): only the maintainer merges a change that comes from a pull request,
  having reviewed it; no automated process or coding agent merges one. The README's
  "Status and support" drops its sentence on whose workshops zab is maintained for.
- DECISIONS D19 says what it decided: Magma on the image, from an installation tree and a
  licence file that are copied to the builder and never committed, its licence step superseded
  by D39. The verification log records the redaction; no decision, result or date changed.
  `workshop/ami/README.md` and the build's comments say that Magma is installed under the
  deployer's licence (#618).
- Two tests' public address is a documentation one (RFC 5737) now, and a test's docstring cites
  its issue alone (#617).
- ORGANIZERS' examples roll out `v0.2.10`.
- **`docs/WORKSHOP.md` is retired** (#629: #639): it was the Oct 9 workshop's plan and runbook,
  and it is out of date. What of it is still true moved: the image and its first boot to
  `workshop/ami/README.md`; the VMs and regions to `workshop/aws/README.md`; the provisioning
  scripts, the roster, the exports and idle stop to `workshop/admin/README.md`; the spare
  hand-over by hand to ORGANIZERS §7.2; the Zulip organization's settings to BOOTSTRAP §5.7.
  Every citation of it now points to a published file or stands alone, in the docs, the comments
  and the few messages that cited it. No behaviour changes.

**CI and tests**

- Python 3.14 (#622: #623). `requires-python = ">=3.11"` admits it, and CI now runs it: the
  `test (3.14)` and `timing (3.14)` jobs. The workshop image and the admin server still run
  Ubuntu 24.04's Python 3.12.
- The config helper's test of a 20000-deep request no longer depends on the Python. Python
  3.14 parses it, a list, and the helper refuses it as having other keys, where 3.11 to 3.13
  refuse it as not JSON. Either way no file changes. A new test raises the parser's
  RecursionError on every Python. The helper itself (privileged) is unchanged.
- New admin scenario A22 (#627: #641), the roster from a channel: a sync, `!roster remove`, a
  sync that doesn't add the row again, `!roster restore`, a rename, and a sync after an
  unsubscription. A2's invitation step reads `not on Zulip` (#628: #636). Participant scenario 15
  reads the sentinel's doctor check (#588: #642).
- Flaky tests fixed: the runner's group-SIGTERM tests wait on readiness, not a delay (#631:
  #640); the twice-main scrub test is timed after a cheap prefix that spends the run's budgets
  (#615: #644); the slow-client console test asks until it gets 200 (#643: #645).

**Known limits**

- The sentinel's DM `!vm` has neither the running turns nor the sign-ins: a topic's `!vm` and DM
  `!status` still show them.
- IAM can't yet be shown to cap the size `ModifyVolume` grows a volume to (VERIFY V18, open): the
  server's code caps it at 1,000 GB, and only through an approved plan.
- `!retire` takes at most 3 rows with `export`.
- `!roster sync` offers a row to anyone subscribed to the channel, whoever added them: read each
  plan's `+` lines before approving it (ORGANIZERS §3.1).

## 0.2.9 — 2026-10-24

0.2.9 had no deployment of its own: 0.2.10 includes it, and its upgrade notes cover this
release's change of the role's policy. New in 0.2.9: `!grow-disk` and `!retire`, a global
admin's approval alone for a destructive or server plan, each VM's disk size, prices by region,
the roster import's hardening, `!fork`, and `zab sentinel` for `!vm` and `!restart` in a DM.

**The admin server**

- **`!grow-disk slug NGB`: a participant's disk, grown** (#553: #556, #557, #560, #561; #563:
  #584; ADMIN §3 action 3, ORGANIZERS §4.1). One row's root volume, to N GB, at most 1,000: a
  change plan, one approver, no phrase (Q16). The dry run shows the volume, its type and size, the
  new size and what the added GB cost a month at $0.08 per GB, and on a running VM the disk's use.
  The apply sends `ModifyVolume` with the size alone, waits until EC2 reads `optimizing` or
  `completed`, then grows the file system online over SSH (`GROW`), and shows the new `df` line.
  A stopped VM isn't started: its next boot grows the file system. Refused at plan time, and
  again at the apply: a size that doesn't grow; a volume modified less than 6 hours ago (EBS's
  limit, with the time to request again), or still `modifying`; a VM `pending` or `stopping`; no
  single VM with the scope and `participant=<slug>`, or one not at the row's address; a root
  volume without every scope tag. The volume's own size on a running VM grows its file system
  alone, at no cost and without the 6-hour wait: that finishes a grow whose SSH step failed
  (#563). By hand, without the bot: ORGANIZERS §7.1.
  - The cost estimate prices each volume at the size EC2 shows, read every 10 minutes
    (`DescribeVolumes`), where it used to assume `launch.py`'s 200 GB (#556).
  - Admin scenario A21 grows a running VM's disk, and a stopped one's file system at its next
    boot; A13 checks that the role can't modify the server's volume, nor one outside the scope.
- **`!retire slug… [export] [unsynced]`: one plan ends named rows** (#559: #564, #565, #566,
  #592, with #567; ADMIN §3.3, ORGANIZERS §5). For each row in turn, alone, it runs
  the separate verbs' scripts: start and wait, idle stop off, the waker off, uninstall, final
  sync, export (with `export`, at most 3 rows), the protection off, teardown, the bots
  deactivated. A row stops at its first failure, and the others go on; a row whose sync fails is
  not torn down unless the command says `unsynced`, which also retires a row whose VM is gone.
  Destructive class: the phrase `retire <n>` (and `unsynced`), and a global admin's approval
  alone completes it (D36). The result is one table, a row per participant and a column per step,
  with each row's time, and says for each row stopped what its VM is left as and how to go on.
  - **Retired rows:** the ledger records each row's uninstall and sync as the separate verbs do,
    and the rows retired. `all` leaves them out for every verb, and so does the above-half phrase
    rule's fleet; `!status all` names them once, under its answer; the console leaves them out
    once their VM is gone; the verbs that reach a VM refuse a retired row named. A deployer clears
    its `host` and `ip` in the roster before a `!launch` or `!adopt-spare` brings it back, and
    both are refused until then; its bots stay deactivated, since only a Zulip organization
    administrator can reactivate them.
  - **The VM synced is the VM torn down.** A row is refused when the VM its steps reach (by its
    address, or by its tag in any case) is not the one tagged with its slug, which its teardown
    ends, and so is a row with two VMs; a row with no VM found is refused unless the command says
    `unsynced`. ADMIN §3.3 gives a deployer the read-only check of the tags and the retag.
  - `teardown.py --strict` fails a VM still read as protected. The 5-minute wait after a
    `!protect` holds a `!retire` back too (`no !teardown or !retire for 5 minutes`). `export` is
    now a reserved slug.
- **A released Elastic IP given again no longer jams the roster** (#604: #606; `workshop/aws/README.md`).
  EC2 gave an address released by a teardown to the next VM launched in the same workshop. The
  torn-down row kept it, and every admin script refused the roster (`duplicate ip`) until a
  deployer edited it. Now `teardown.py --roster`, which `!teardown` and `!retire` pass, clears the
  `ip` of each row at an address it released, keeping its `host`. `launch.py` and
  `adopt_spare.py` clear the `ip` of another row at the address EC2 shows on the VM they record,
  which also unsticks a roster stuck already: `!launch` the row whose VM has it, as the refusal
  now says. A spare handed over by hand (ORGANIZERS §7.2) is never taken for a stale row:
  `launch.py` only reports it, and `adopt_spare.py` refuses a spare whose address a row holds
  with its host keys. `scan_hosts.py` replaces a pinned key that the VM's console vouches for
  (above).
- **A global admin's approval alone completes a destructive or server plan** (#558: #562;
  DECISIONS D36). `!teardown`, `!deactivate-bots`, `!retire` (and the rebind class, when
  it lands) still take `destructive_approvals` distinct approvers from the organizers, but one
  approval from a global admin completes them, whatever was given before, the requester's own
  included. `!new-workshop` takes one global admin. The typed phrase is still required. The answer
  names the rule: `✅ P-50 approved (a global admin's approval)` or
  `✅ P-50 approved (2 distinct approvers)`; the approval message says
  `It takes 2 distinct approvers, or a global admin alone`. `admin.toml`'s loader (`config.py`,
  privileged, D32) accepts a workshop with fewer approvers than `destructive_approvals` when the
  server has a global admin, and `!new-workshop` needs one global admin rather than
  `destructive_approvals` of them: every `admin.toml` the 0.2.7 loader accepts, this one accepts
  too. Admin scenario A9 has a teardown approved by a global admin alone.
- **Each VM's disk size, in the console and `!status`** (#552: #555; ADMIN §4.2, ORGANIZERS §3.6
  and §3.9). The console shows the disk as `152 of 194 GB (78%)`, in binary GB as `!vm` and
  `df -h` count them, in the fleet's row and on the VM's page. `!status` keeps the percentage,
  and gives the free space of a disk over 90% full: `disk 92% (15 GB free)`. The VMs' read is
  unchanged: `status.py` keeps more of the same `df` line. A read from before the release shows
  the percentage alone. Admin scenarios A6 (a full disk) and A11 (the console's sizes) check both.
- **Prices by region** (#499: #581; ADMIN §11.2). The cost estimate's prices are by region and
  instance type, checked against AWS's price lists on Oct 23 (the r7a prices were slightly off).
  A workshop in a region without prices shows `no prices for <region>` instead of US prices, in
  `!status` and the console.
- **The roster import revokes a corrected address's invitation** (#322, #327: #576; ADMIN §3.1,
  ORGANIZERS §3.1). An e-mail change of a row not on Zulip, while an invitation to the old address
  is open, used to be refused until a Zulip administrator revoked it. Now the plan says
  `the apply first revokes the open invitation to the old address`, and the apply revokes it
  before it writes the roster. A revocation that fails refuses the import, and nothing is written.
  The provisioner's key sees only the invitations it sent: one sent by hand is still revoked by an
  administrator. Hardening (#327): a hand-edited `zulip_user_id` such as `0101` reads as user 101,
  and one that isn't digits refuses the roster; an uploaded `github` given as `@alice` or
  `https://github.com/alice/` is `alice`; `status.py` reads a VM's status of the wrong shape as
  nothing, not as an error row.
- **A stranger's window survives a failed record** (#510: #579). When the audit record of a
  closed window failed, the window was lost and the stranger's message went unanswered; now the
  window is kept and the message answered. With #375's tests, and its decision: the backups have
  no retention limit, since each is encrypted to the deployers' keys of its day (ADMIN §1.7).
- **v0.2.8's two changes** (its entry, below): a plan that needs a typed phrase shows its approve
  line in a code box with a copy button (#544), and a command sent as code gets an answer and
  never runs (#547).

**For participants' VMs**

- **`!fork [--name NAME] prompt`: a copy of the topic's session, in a new topic** (#202: #568,
  #572, #580; SPEC §7.11; quickstart). In a topic where the bot has a session, it starts
  `<topic> ⑂ 1` (or `⑂ NAME`), from a copy of the conversation through its last completed turn
  and of the files, uncommitted changes included, on a branch of its own, and runs the prompt
  there while the topic carries on. The parent topic gets a pointer, and, once the fork first
  answers, a link to that answer, which the parent's agent sees with its next message. The new
  topic works like any other. Codex forks with `thread/fork`, Claude with `--fork-session`; the
  parent's session is only read. E2e scenario 12 checks both agents: a fork from an idle topic,
  and a fork while the parent runs, whose turn completes as it would have.
- **`!vm` and `!restart` in a DM, even when the bridge is down** (#204, part 2: #573, #575; SPEC
  §4.6, §13.1). `zab service install` now also installs `zab-sentinel.service`, which runs
  `zab sentinel`: for each bot, its own Zulip queue for DMs. It answers the owner's `!vm` (the
  bridge's state: "bridge running, last Zulip event 40 seconds ago", "… no Zulip event processed
  for 7 minutes: send !restart", "bridge not running (failed)"), `!restart` (restarts
  `zab.service`, then confirms once it processes Zulip events again, within 2 minutes) and
  `!restart codex` (the Codex daemon, which also frees idle Lean servers' memory) in a one-to-one
  DM to either bot. Once the sentinel listens, the bridge stays silent on those two in DMs; it
  still answers DM `!vm` itself where the sentinel didn't receive the message, and a topic's
  `!vm` is the bridge's, with the turns and sign-in. While a rollout or a final sync holds the VM
  (idle stop's `/run/zab-idle-stop.hold`), both restarts are refused: `--lean-reclaim` and
  `--restart-codex` stop the bridge on purpose. A command the sentinel can't carry out gets a
  short "⚠️ … failed" reply. The sentinel's queue and reads never count as activity for idle
  stop. In e2e scenario 15's two runs, DM `!vm` got the sentinel's one reply in 3.1 s,
  `!restart` was confirmed in 46.5 to 58.7 s, with the bridge stopped too, and `!restart codex`
  in 3.2 s.
- **A `--tag` release installs from the public repository** (#593: #600), or from `ZAB_REPO`.
  The fleet installs a wheel, as before (`!rollout`'s), so nothing changes for it.

**Docs and publication** (#593)

- The license is MIT, Andrew V. Sutherland, with the package's metadata (#594). The README is
  for a public reader, with a `CONTRIBUTING.md` (#601). The documents, code comments and tests
  name machines and people by role (#598, #599, #602, #603, #608, #613, #614).
- BOOTSTRAP is a deployment-neutral runbook, with a new region end to end (#427, #529: #582);
  a second deployer machine, the secrets sealed between uses, and a secret replaced on a running
  server (#516, #406: #586); ADMIN's drift fixed, V5 closed, and a rebind by hand (#332, #397:
  #577).
- ORGANIZERS' examples roll out `v0.2.9`.

**The test harness**

- New admin scenarios and steps: A21 (`!grow-disk`); A9's step 6b (`!retire`, and the roster
  after a released address is drawn again); A2's revocation of an invitation (skipped while the
  organization lets only administrators invite); A13's `ModifyVolume` probes and its
  `AssociateAddress` of a fleet address onto a foreign interface (#415: #585); A6's full disk and
  A11's sizes (#555). New participant scenario 15 (the sentinel), and scenario 12's `!fork` parts.
- The harnesses: a VM the test waker started again is taken as it is; scenario 14 is in the fast
  group; the watchdog's bound is read from the installed unit; the admin runner confirms a
  server read `running` before using its address (#305, #493: #583).
- Flaky tests fixed: the login wait's fake tick (#545: #550), the fake claude's stop (#548:
  #551), a held turn's process, the logged ages, the 64-MiB re-pack bound and leaked slices (#590,
  #605, #609: #612). No tracked file holds an invisible character, and a test keeps it so (#388:
  #574); #351's limits are stated as accepted (ADMIN §2.7).

**Known limits**

- The sentinel's DM `!vm` has neither the running turns nor the sign-ins: a topic's `!vm` and DM
  `!status` still show them.
- IAM can't yet be shown to cap the size `ModifyVolume` grows a volume to (VERIFY V18, open): the
  server's code caps it at 1,000 GB, and only through an approved plan.
- `!retire` takes at most 3 rows with `export`.
- The roster import's revocation of an invitation (#322) is tested offline only: admin scenario
  A2 skips it while the Zulip organization lets only administrators invite.

## 0.2.8 — 2026-10-22

0.2.8 changes the admin bot alone: a plan that needs a typed phrase shows its approve line
(#544), and a command sent as code gets an answer and never runs (#547). It had no deployment of
its own: 0.2.10 includes it.

**Upgrade notes.** Nothing that the participants' VMs run changes: the release needs no rollout.
`admin.toml`'s shape, the role's policy and the units are unchanged, and the files host needs no
update.

**The admin bot**

- **A plan that needs a typed phrase shows its approve line** (#542: #544). Zulip's web client
  shows a message's widget instead of its text, and such a plan's widget had ❌ Reject alone. The
  screen showed that button and nothing else, and the line to send was only at the end of the
  folded plan (`!idle-stop 60 all`, Oct 21). Now its approval message has no widget, and every
  client, web, desktop and phone, shows this text:

  ````text
  P-<n> `<command>`: approve by sending this plan's approval line, exactly as it is. A plan like this one has no Approve button. Point at the line below and click its copy button, at its top right (or type the line), then send it as a new message.

  ```text
  !approve P-<n> <hash6> <phrase>
  ```

  It takes 1 approver. To reject, send `!reject P-<n>`.
  ````

  With two approvers, its last paragraph is
  ``It takes 2 distinct approvers: each one sends that line. To reject, send `!reject P-<n>`.``
  The web client gives the code block a copy button, which copies the bare line as plain text.
  A plan with no phrase is unchanged: ✅ Approve and ❌ Reject, and the same text for clients
  without widgets. Approving is unchanged too: the hash, the phrase, who may approve, and the
  message the plan is bound to.
  - ORGANIZERS §2.3 describes both kinds, and what to do when a pasted approval gets no 👀, and
    §8.1 says the same; ADMIN §2.4 and §2.5 give the reasons, from Zulip's source, and §7 the A1
    and A9 checks; NEW-WORKSHOP's approval step names the code box.
- **A command sent as code gets an answer, and never runs** (#546: #547). A copy and paste often
  sends a command as code: Zulip's compose box pastes a copied code span, or one line copied from
  a code block, as an inline code span, and a block copied with its newline as a fenced block.
  The grammar takes no such message as a command, so it got no 👀 and no answer. Now a message
  from a sender the bot recognizes, in a place it reads, that is, whole, one command as code (an
  inline code span, or a fenced block of one line with no info string, `text` or `Text only`,
  whose text starts with `!` and one of the bot's verbs) gets this, each time, with no 👀 and no
  audit record:

  ```text
  ❌ not run: your message is formatted as code, so it is not a command. Send it as plain text, starting with `!`: copy it with the code block's copy button (top right), or paste it and press Ctrl+Z (Cmd+Z on a Mac) once to undo the formatting. On a phone, type it.
  ```

  Nothing in it runs: the grammar is unchanged, and the message goes no further than the check.
  Other code and a command quoted in a sentence get no answer, and a stranger's message gets what
  it got before, never this answer.
  - ORGANIZERS §2.1, §2.3 and §8.1; ADMIN §2.1, §2.2, §2.5 and §7's A1.

**The test harness**

- Every plan that an admin scenario requests checks that its approval message shows the plan's
  exact approve line (#544). A1 checks that a plan with no phrase still has both buttons (#544),
  and the answer to a command sent as code (#547); A9, that a teardown's approval message has no
  widget (#544).

**Docs**

- ORGANIZERS' examples roll out `v0.2.8`.

## 0.2.7 — 2026-10-21

0.2.7's admin status reads no longer count as logins for idle stop (#514), the Oct 9 image's
`sage` gets the newer images' wrapper (#536), a message received as Zulip goes away is answered
(#533, #537), and keys stay out of tracebacks and Zulip posts (#525, #530, #531).

**Upgrade notes.** No unit is new, and Caddy's configuration is unchanged. A VM gets `zab-monitor`
at its next idle-stop step (`!idle-stop N`, or a rollout with `idle-stop=`); until then, each
status read of it is made as `ubuntu`, as before. The files host needs no update.

**For participants' VMs**

- **The admin server's status reads are not logins** (#507: #514). Idle stop used to count the
  admin bot's `!status` reads as logins, so a read that overlapped its once-a-minute check kept
  the VM up for another timeout. Now `status.py`, which the bot and the console's collector read
  through, reads as `zab-monitor`, and idle stop leaves exactly that user's sessions without a
  terminal (`zab-monitor@notty`) out of its logins. People's sessions count as before: `ubuntu@…`
  (deployers, the rollouts, `!final-sync`) and `agent@…`.
  - **A `zab-monitor` session is the read and nothing else.** Its login shell is the read, so
    every way in runs it, EC2 Instance Connect's keys included; its keys, copied by idle stop on
    every tick from `~ubuntu/.ssh/authorized_keys` (plain key lines only), are each forced to that
    command with `restrict`: no terminal, no forwarding. One sudo rule lets it run that root-owned
    script as `agent`, without arguments, and nothing else. An Instance Connect key may still
    forward ports and sockets, and use sftp where sshd serves it itself, as it may for `ubuntu`.
    Root on a VM (`ubuntu`, and `agent`, which has passwordless sudo) can still make such a
    session anything (DECISIONS, 2026-10-19).
  - **The fallback.** Where the user can't log in, or its read fails on the VM, the read is made
    as `ubuntu`, as before, and counts as a login. A timeout, or a VM that SSH can't reach, gets no
    second try.
  - On a test VM, the reads took a median 1.05 s, at most 1.64 s.
- **Sage on the Oct 9 image** (#482: #536). That image's `sage` is a plain link to the conda
  environment's, which leaves Sage's own programs off `PATH`, so Sage's `gap()`, `giac()` and
  `r()` failed there. Each release rollout now puts the newer images' 9-line wrapper in its place,
  which puts the environment's `bin` first on `PATH`, and only where the link is exactly
  `/home/agent/miniforge/envs/sage/bin/sage`, as the Oct 9 build made it. It first records the
  link in `~agent/.local/state/zab/sage-wrapper.json`; `sage_wrapper.py remove` puts it back
  (`workshop/admin/README.md` §6), and `!uninstall` leaves the wrapper. The Oct 9 tools list's SageMath line then
  says these work. On a VM from the Oct 9 image, with the environment's `bin` first on `PATH`,
  which is all the wrapper does, Giac, GAP, R, Singular and Maxima answered through Sage.
- **A message received as Zulip goes away is answered** (#532: #533). A first prompt in a new
  topic that reached the bridge just as Zulip became unreachable failed at its session's card, and
  was then dropped: claimed, but never answered, even after Zulip came back. Now a creation that
  fails because Zulip doesn't answer (a transport error, a 5xx, a 429) keeps its prompt, and the
  bridge creates the session after its next successful poll, before that poll's events. Any other
  failure gets its `⚠️` reply, as before. If the card's post reached Zulip but its answer was lost,
  the retry posts a second card; there is still one session and one answer.
- **Its follow-ups** (#534: #537, SPEC §7.2, §7.8.2):
  - when Zulip answers polls but keeps refusing a pending creation, the bridge retries it after
    1 s, doubling up to 60 s, without posting its pending answers again or logging the outage
    again; before, it retried every second, posting them each time;
  - a pending first prompt whose sender can't be checked, because the user list couldn't be read,
    is kept until it can be;
  - **a pending first prompt older than 2 hours now gets a `⚠️` instead of running late:**
    `This message could not start a session within 2 hours and has expired; send it again if it's
    still needed.`, linked to it, and is dropped, as the catch-up runs no request older than 2
    hours (SPEC §7.8.1). That holds at a start too, after a VM stayed off longer with such a prompt.
    Senders the bots don't take get no reply, as before.
- **Keys kept out of tracebacks** (#527: #531). `ZulipClient.from_zuliprc` names a malformed
  zuliprc as `<path>: <error type>` and never quotes its line, which configparser's errors do. On
  the VMs, only `zab sentinel`, which no unit runs yet, printed the line, in a traceback; the
  bridge (`zab run`), `zab init` and `zab doctor` already gave the type alone, and give the same
  text, except that a missing part now reads `no key in [api]` where they said `KeyError`.

**The admin server**

- **Keys kept out of Zulip posts:**
  - the admin scripts' `load_zuliprc` names a malformed zuliprc as `<path>: <error type>`, never
    its line (#523: #525). Before, a `!roster import` that changes an e-mail could be refused
    with a provisioner zuliprc's malformed key line in the refusal, which the bot posts (such as
    `key <32 characters>`, with no `=`, which the scrubber doesn't recognise); and
    `zulip_provision.py`, `provision_repos.py`, `new_workshop.py` and `move_bots.py` could print
    it in a traceback or their error line;
  - the scrubber learns a bot's key in every form configparser reads: `key:`, `KEY =`, any
    spacing, a value continued on indented lines, any section, and before the first header
    (#526: #530). Before, only `key=` lines. A continued value is read only in a file of at most
    4096 characters (a zuliprc has a few hundred), and a malformed file never fails the reload;
  - the bot's preflight, the wake checks and the waker give the same text as before for a
    malformed zuliprc, and `no key in [api]` for a missing part (#531);
  - `push_waker.py`'s direct mode, the files host's, names an AWS config that doesn't parse by its
    error type, never its line (#525).

**The test harness**

- A scenario's clean-up that fails is tried again (up to 3 tries, 15 s apart), and one that still
  fails is a run problem naming what it left on the VM, which stops the run where the later
  scenarios can't run with it; both runners keep `pytest.log` (mode 0600), and the admin runner
  sweeps it for the rig's secrets (#517: #518).
- A secrets file the harness can't read is named in a run problem, never quoted (#519: #522).
- An SSH connection that failed before its command ran (the connect or the banner) is tried
  again, 3 tries 5 s apart, within the caller's timeout, and each retry is in the report's notes
  (#517: #535).

**Docs**

- The image's runbook, now `workshop/ami/README.md`, "The images": the Oct 19 images, and which
  image `!new-workshop` takes: the region's newest `available` image with the fleet's scope tags,
  by creation date, refusing a tie; with a read-back to paste (#515: #521). ORGANIZERS §3.5: a
  workshop's image is the one its plan names.
- BOOTSTRAP §6.1 copies the current image into a new region, after checking that it is still its
  source region's newest (#524: #528).

**Known limits**

- Until a VM's idle-stop step, each read of it first gets one refused `zab-monitor` login, about a
  second, which its sshd logs as `Invalid user zab-monitor`, then reads as `ubuntu`, which counts
  as a login, as before (#514).
- The console's collector still skips VMs with idle stop in its own reads (ADMIN §4.1): reading
  them too is the rest of ADMIN §8.3's P-a, deferred.

## 0.2.6 — 2026-10-19

0.2.6 brings the admin server's console and cost estimate (#489), `!tools` and the agents'
"Software on this VM" section (#475, #486), the first-boot and wake-up cache warm-up (#464, #479,
#484), and the wider image (#474).

**Upgrade notes.** The deploy starts `zab-admin-collector` and `zab-console`, installed and dormant
since 0.2.4, rewrites Caddy's configuration (request buffering and read timeouts, below) and
restarts Caddy; the console is served at the server's `console_url`. A VM gets `!tools`, the
tools list, the instructions' tools section and `zab-warm-cache.service` at its next rollout, and
first runs the warm-up at its next boot or wake. The files host needs no update.

**For participants' VMs**

- After every boot, a waker's start included, `zab-warm-cache.service` reads into memory, in the
  background, what the agents are about to open: the agents' CLIs first (Claude Code and the Codex
  package, about 0.63 GB; #484), then the shared Mathlib and its toolchain, then, on a VM whose
  participant used Oscar in the last 7 days, the Julia files read or written since (#479). "Used"
  means Oscar's cache was read or written, a `Pkg` operation included; `warm_cache.py`'s docstring
  has the rule and its limits (`workshop/admin/README.md` §2.3). Its reads begin 10 s after the bridge is up, or after 2 minutes if it
  isn't. They run under cgroup caps of 80 MB/s and 1500 IOPS, and stop at half the memory
  available once the bridge is up.
  - On a test VM, one boot each (#464), a first `import Mathlib` took 109.7 s without it,
    84.6 s when started right after the start, and 10.1 s once the warm-up had finished, 179 s
    after boot (4.9 s warm).
  - A cold `using Oscar` took 30.3–32.8 s (#464, three boots); after a warm-up that read Oscar,
    15.8 s, as fast as warm (15.9 s; #479, one boot). With the CLIs and Oscar the warm-up read
    12.21 GB in 208.9 s (#484).
  - A release rollout installs and enables it, `!adopt-spare`'s included, without starting it, so
    each VM first runs it at its next boot or wake; `!uninstall` removes it (#461: #464; #475:
    #479; #483: #484).
- `!tools`, in a DM or a topic to either bot, lists the VM's software from `/etc/zab/tools.json`:
  by area, each tool with its version, the command to call it and a summary. The bridge answers it
  itself, never through a turn (3.1 s in e2e scenario 6); a missing or unreadable list gets one
  plain sentence (#475: #477). Images from #480 on carry their own list. On a VM without one, such
  as one from the Oct 9 image, each release rollout installs that image's list
  (`tools-nt-agents-2026-v3.json`, 22 tools) less any tool the VM lacks; it never replaces an
  image's own.
- The agents' instructions name exactly the tools of that list. Each release rollout replaces
  their "Mathematics" and "LaTeX" lists with a "Software on this VM" section made from it, with a
  standing rule: use the right tool unasked, prefer the listed call, say which tool gave a result,
  and run interpreters with stdin closed. Without a usable list the section says so and tells the
  agents to check that a tool exists first. The header names no field or dates. No string of the
  list can become a Claude Code `@` import: a call keeps an `@` only right after an ASCII letter,
  digit or `.`, or is left out, and in other text every `@` becomes U+FF20. That was checked live
  against Claude Code 2.1.302 and the fleet's 2.1.283 (#475: #478; #486: #488).
- The gift texts, in each sandbox's description, "Start here" and the quick-start's step 1, name
  ChatGPT Pro (#477). Existing "Start here" topics are not edited; descriptions are (*Known
  limits*, below).
- The bridge logs each `claude auth status` it runs: what asked for it (`!status`, `!vm` or
  `!login`), and its end, with its pid, how it ended, after how long and any refresh lock it left.
  A `zab doctor` run (a rollout's, or an admin `!status` read's) is a process of its own and logs
  none: at a lost race it shows only as a lock owner that isn't the bridge's. A turn logs its wait
  for an `auth status`. A lost OAuth refresh race logs the CLI's refresh lock: when it was touched;
  the pid its owner record names (alive, as which command; gone; or a zombie; and whether it is the
  bridge's own); how long before the lock that record was written, since a record can outlive its
  lock; and the legacy lock, if there is one. Only a command's name is logged (with `auth status`
  or `-p`), never the arguments that hold a turn's prompts; the lock and its owner record hold no
  credential. A turn still waits at most 15 s for an `auth status` (#483: #484). This doesn't fix
  #483's race (71.7 s): the new lines will show it if it recurs.
- Recovery (#306: #504). A Codex thread refused when its session reopens (one loaded with an
  unverified git identity) now puts only that session in `error`, and the rest of the reopen round
  goes on; before, the round stopped as if Codex were down. A message to a session in `error` is
  held and answered once, `⚠️ Error: this session needs recovery; use !status to retry.`, instead
  of an endless `⏳ Waiting for a free slot or backend.` `!status` in the topic also retries a
  session whose backend was down. A Codex turn that ends while its session reopens gets its own
  answer, not "Warning: stored turn no longer active.", unless another client ran two newer turns
  meanwhile (SPEC §8.4). The contract gains `SessionRefused` (additive; only Codex raises it).

**The admin server**

- **The console** (ADMIN §4, ORGANIZERS §3.9; #489: #490, #494, #495, #496, #497), at the server's
  `console_url`:
  - `zab-admin-collector` reads each workshop's VMs from EC2 every minute (state, launch time and
    type; termination protection at most every 10 minutes), the waker's status, the audit log, and
    the values of every `!status` the bots answer. It reads a running participant VM itself, every
    10 minutes, only while that VM's last read, made since its boot and since any apply of
    `!idle-stop`, `!rollout`, `!launch` or `!adopt-spare` naming it, showed idle stop off
    (ADMIN §4.1; why: #507, open). On a fleet with idle stop, each VM shows as its last `!status`
    read it, with the read's age. It writes a scrubbed snapshot and audit view, with no argument
    list, for the console.
  - A cost estimate per VM and per workshop, of the runs, the 200 GB volume and the IPv4 address:
    this month, projected to its end, and running hours today. Its prices are on-demand estimates
    for us-east-1, us-east-2 and us-west-2, kept as a constant (ADMIN §11.2; V13, against the
    bill, is open), and only the runs the collector saw count. While the collector runs, `!status`
    ends with the workshop's line, such as
    `cost (estimate): $412 this month, $1,050 projected · 9 of 40 running`.
  - `zab-console` serves the pages, refreshed every minute: the workshops; a workshop's totals,
    cost, open plans and one row per VM, problems first, with `!vm`'s bars; a VM's page, with the
    commands to copy into Zulip; the last 50 actions. VMs and roster rows appear by slug only,
    never with the roster's name or e-mail; the actions list names the Zulip users in each record:
    requesters, approvers, and anyone refused. A CSP allows only the console's own stylesheet and
    script, nothing inline. It is read-only: every change is still a command in Zulip.
  - Sign-in: `!console` sends a link by DM, valid for 5 minutes and once; the server keeps only its
    SHA-256. A session lasts 12 hours. Global admins see every workshop, a workshop's organizers
    theirs, and removal from the allowlists signs out at once. Each sign-in is audited
    (`console_login`), unless the bots restarted between the link and its use.
  - Caddy now buffers a request's body, up to its 16 KB limit, before passing it on, and gives its
    headers and its body 10 s each, so slow clients can't hold the console's 32 slots.
  - Admin e2e A11 checks that the console's page lists the workshop's VMs, and that a fresh `GET`
    through Caddy answers 200 while 40 clients trickle `POST` bodies (#497).
- The admin bots put 👀 on each command they take, at once, before its read or dry run (#466,
  #467). It is best effort,
  skipped while the request budget is down to its reserved third, so a missing 👀 alone is no
  reason to send a change again.
- `!final-sync` holds idle stop off on each VM while it syncs (#370, #462), best effort: a hold
  the VM refuses lets the sync run without it, and a VM whose hold connection fails isn't synced.
  The hold is released once the sync has ended on the VM, and left to lapse within the hour when
  the connection was cut, since the sync goes on there. It covers the sync alone, so
  ORGANIZERS §5.2's `!idle-stop 0` for the rows that end stays.
- `!adopt-spare` refuses at plan time a spare that isn't running, naming `!start`, or whose SSH
  doesn't answer yet; the apply checks again before it retags the spare (#455, #463).
- `power.py --wait`, which the month-end and manual runs use (no bot command passes it), waits for
  all its VMs under one deadline, 10 minutes after the last request plus one round: about
  11 minutes for up to 128 VMs whose SSH is silent, within the runner's 15. A VM that fails the
  wait counts as failed only (#334, #503). Every `power.py` call, the bots' `!start` and `!stop`
  included, now gives an EC2 request 2 tries of at most 10 s to connect and 20 s to read, so a
  throttled start fails that VM after one retry: send it again.
- A teardown that goes stale names the rows whose state changed, as in `since the plan: alice:
  synced after its uninstall → not uninstalled, not synced`: at most 20 changes in all, then
  `and N more` (#376, #502). ORGANIZERS §5.3: a row that was never launched needs `unsynced`, so
  tear it down on its own.
- The admin bot (#347: #505, #506) warns, in the topic `membership`, about any of its channels
  that isn't private (at start and hourly), and changes nothing. It backs off after errors, from
  1 s up to 2 minutes; answers a `!roster show` of a row removed meanwhile; remembers a failed user
  lookup for a minute, instead of asking again at each message; no longer lets a second signal cut
  its shutdown flush; and gives a refused `!roster import` of another workshop's slug its own hint,
  at most once per sender every 10 minutes.
- The runner, the wake monitor and the starter wait with `asyncio.timeout`, so their stops are
  never lost on Python 3.11 (#491, #500); the waker's and the bridge's `wait_for` remain (#498,
  open). The server runs 3.12, where `wait_for` already behaved; the one change there is that a
  step started after its deadline whose script has already exited counts as exited, not timed out.
- `deploy.sh --review` ends with the commands to sign, verify and push the release's tag, which
  paste as they are in any directory, or with `No tag command:` and the reason (#468, #469).
  v0.2.5's copy, which reviews this release, still prints its placeholder.

**The image** (not in the wheel; `workshop/ami/README.md`, DECISIONS D34, D35)

- The image built at this release passed all 59 tools' checks; on a fresh instance its first-boot
  warm-up took 894 s, `SMOKE-RESULT 0` held before and after a reboot, and it used 36 GB (#512).
  A VM from an older image gets only what the rollout brings.
- The build writes `/etc/zab/tools.json` from `tools.toml`, only once every tool has passed a real
  computation, and `build_ami.py --smoke` checks the list again on a fresh instance (#474: #480).
  `!tools` and the instructions read it.
- The wider stack (#474: #481): Singular, polymake, Maxima, R (with tidyverse, data.table,
  rmarkdown, knitr and IRkernel), Octave, Macaulay2 1.26.06 with gfan and msolve from a fixed PPA
  snapshot and its other helpers from Ubuntu's archive, atlas, Z3, CaDiCaL, pandoc, Graphviz,
  gnuplot and ImageMagick; 150 hash-pinned Python packages, among them SciPy, pandas, NetworkX,
  scikit-learn, cvxpy, OR-Tools, SnapPy and Regina; HomotopyContinuation.jl 2.22.4 in Oscar's
  environment, whose listed call runs as written (#486: #488). The first-boot warm-up reads about
  1.9 GB more. `sage` is a wrapper that puts its environment on `PATH`, so Sage's `gap()`,
  `giac()` and `r()` work (#480); VMs from the Oct 9 image keep the plain link (#482, which 0.2.7
  fixes).

**CI and tests**

- The offline tests run in parallel (pytest-xdist): a pull request's jobs took 5:28–6:20, against
  10:10–13:38 before (#473: #476). Five offline tests of several seconds are `slow` and run on
  pushes to `main` only. CI installs `age`, so the backup tests run. Long parametrized ids are
  abbreviated: printing them whole hung four CI runs.
- The CPU-ratio tests (the export re-pack, the scrubber's twice-main) run alone in new
  `timing (3.x)` jobs, against references timed in the same run, and skip under xdist (#485:
  #492; #508, in which twice-main re-measures once before it fails).
- Every offline test has a timeout (120 s, 300 s for `slow`; pytest-timeout), and a backstop ends
  a worker whose teardown hangs, so a hang fails by name, with its asyncio tasks' chains printed.
  ruff bans `asyncio.wait_for` in the admin server, `src/zab/testing` and the admin tests' fake
  Zulip (#491: #500).
- Four test races are fixed: a `/proc` read (#501); a fake `claude` rewritten under a running one,
  and a command line read before its `execve` ended (#509); and a pidfile written before the output
  (#511).

**Docs**

- ORGANIZERS §3.9, the console: signing in, what each page shows, how fresh it is, and why not to
  refresh it with routine `!status all` (#497; why: #507, open). BOOTSTRAP §12 checks it from the
  deployer's machine.
- The files host's update runbook: step 0's blocks inline and in order, each with what it prints;
  the selftests push over SSH (#470: #472).
- BOOTSTRAP §9 and the adminserver README quote the review's tag commands (#469).

**Known limits**

- A full `!provision zulip` rewrites every sandbox's description, so the next full run in a
  workshop changes its "ChatGPT gifts" to "ChatGPT Pro gifts" (#477).
- Each admin `!status` read of a running VM is an SSH session, which idle stop counts as a login
  (#507, which 0.2.7 fixes): don't refresh the console with routine `!status all` (ORGANIZERS
  §3.9).

## 0.2.5 — 2026-10-18

**For participants' VMs**

- A VM that idle stop powered off answers the message that woke it much sooner. On a test VM a
  waking DM was answered in 15.5 s and a waking mention in 19.6 s; 0.2.4 took 78–83 s (e2e
  scenario 10). The bridge starts its listener and answers the catch-up first; it confirms its
  sessions' cards and reconciles their topics afterwards, in the background, at the lowest
  priority, and only while a third of the per-minute request budget stays free for answers. A
  session's card is confirmed before anything is posted in its topic. Start-up no longer marks
  every session as recently used. A message sent while Zulip was unreachable is still answered
  after the event queue is lost (#443, #447).
  - Channel privacy is now cached for at most two minutes, less when Zulip reports a change to the
    channel (a VERIFY item, SPEC §4.10), so a session in a channel just made public can take that
    long to become read-only.
- Claude's first answer in a new topic no longer waits about a minute after `!status` or `!vm`
  (e2e scenario 1: 6.2 s, was 73–76 s). Those commands stop waiting for the bridge's own
  `claude auth status` after 2 s; that used to kill it, mid-refresh if one was running, which could leave Claude's
  refresh lock behind for a minute. Now it runs to its end, and at its own 30 s limit gets SIGTERM,
  which lets the CLI remove the lock, 10 s before any SIGKILL. The bridge starts no `auth status`
  while a turn of the same account is starting, and a starting turn waits up to 15 s for one that
  runs. A lost refresh race is retried on a schedule that outlasts a stale lock; when every retry
  loses, the answer is one plain sentence (#450, #451; #307).
- `!vm` and `!usage` give CPU use in CPUs: `sage 3.2 GB memory, 2.1 CPUs`, `1.4 of 8 CPUs`
  (#441, #444).
- Links to source files on the file server keep their line (`check.gp:42` opens at line 42; a range
  opens at its first line), and the agents' instructions say that files there render, with
  highlighting for the languages listed (#448, #449). **Rollout note:** update the files host
  (below) before rolling this release out, or the instruction is false.
- quickstart: "Your VM sleeps when idle" (its 15–20 s needs a fleet on 0.2.5); the Oct 9 sentence
  about agent commits is gone (#440, #454).

**The admin server**

- `!new-workshop` on the server's bot creates a workshop: its bot, its two channels, its key pair,
  its directories and its `admin.toml` entry, through a root helper that validates the whole new
  file; two global admins approve it (#418: #421, #423, #424, #428). The helper runs the system
  Python with a minimal import closure, can't rewrite the nftables or trust files, and sees neither
  the rest of `/etc/zab-admin/secrets/` (only `bots/`) nor `/var/lib/zab-admin`, with the fleet key
  and the participants' keys (#437, #438).
- The server's role is scoped by one fleet-wide tag, `zab-scope`, instead of by workshop names, so a
  new workshop in a region already set up needs no IAM change (#422: #425, #426).
  - **Upgrade note:** v0.2.5 refuses v0.2.4's `admin.toml` (`[global]` needs `scope`, `regions` and
    `instance_types`; a workshop takes no `tag`), and the deploy's self-check loads it, so a plain
    upgrade fails. Migrate in this order, while no plan is pending: first, the account owner tags
    `zab-scope=<scope>` on every workshop of the v0.2.4 `admin.toml` (its instances, spares
    included, their volumes and Elastic IPs, and its key pair; never the workshop's own image or
    group, since a second scoped group in a region breaks `!new-workshop`'s lookup, ADMIN §2.9),
    with their own profile, since the role can't, and reads it back; v0.2.4 ignores the extra tag.
    Then deploy v0.2.5, installing `admin.toml` in v0.2.5's shape (ADMIN §2.1) at its prompt:
    each region set up first (BOOTSTRAP §6.1), and each entry's `ami` and `security_group` the
    region's scoped ones. Then replace the role's policies with v0.2.5's render (ADMIN §5). The
    tags come first: v0.2.5 finds a VM only by every scope tag, and its policy acts only on what
    carries `zab-scope`. Review the release with v0.2.5's own `deploy.sh --review … --since
    v0.2.4`: v0.2.4's copy prints another SHA-256.
- `!status` answers with the plans' table and a few readable lines, never raw JSON, and reads a
  stopped VM from EC2 alone (3.3 s in admin e2e A7); the server's `!help` mentions SEL only where
  it applies (#439, #453).
- `!adopt-spare` turns the waker on for the late joiner when the fleet's waker is on (#440, #454),
  and no longer stops at its fifth step because the row's checkout is cloned only at the next one
  (#458, #459). Admin e2e A20 runs a late joiner's adoption end to end (#456, #457).
- Releases: `release-paths` lists only what the server runs, `privileged-paths` the files a
  signature certifies were read (DECISIONS D31, D32), and `deploy.sh --review` shows a per-file
  summary, then the privileged diffs, newly privileged files whole once, and `uv.lock` and the
  build constraints as packages and pins. `--wheel` builds from a minimal tree with the pinned
  backend only, and refuses build hooks, `hatch.toml` and `[tool.uv]` (#432, #436, #452).

**The files host**

- A safe update runbook: the new release is staged beside the running service and tested through a
  tunnel, before a switch and a rollback that are each one `&&` chain of renames; and an
  open-and-close block for its SSH (#442, #445). GAP and Macaulay2 are highlighted (#449).

**Docs**

- BOOTSTRAP sets up the server and its first workshop only; later workshops come from
  `!new-workshop`. Each region is set up once (§6.1: `zab-fleet` and its image). ADMIN §8.4's
  cutover of a fleet launched before its server is a two-stage canary (#417, #420).
- BOOTSTRAP: a dedicated deployer key for every key role, never a personal key; the key swap
  through EC2 Instance Connect; the shared-address check; fixes from the first production
  bootstrap, on Oct 17 (#429, #430, #431, #433, #434, #452).
- NEW-WORKSHOP: the global admins' runbook for `!new-workshop`, including what its restart does to
  the other workshops (#424, #428).
- ORGANIZERS: idle stop and the waker from launch day, for every workshop; `lean-shared` at launch;
  the daily break routine; the end of a workshop on the rows that end only (#440, #454).

## 0.2.4 — 2026-10-16

**For participants' VMs**

- Claude steering is on by default: a message sent while a Claude turn runs goes into that
  turn (↪️), as with Codex. `[backends.claude] steer = false` turns it off; then such
  messages are held (⏳) for the next turn, as before. `push_config.py` writes `steer = true`
  unless given the new `--no-claude-steer`, so a rollout no longer turns steering off when
  `--claude-steer` is forgotten; `--claude-steer` is still accepted and changes nothing. Its
  summary line always says `claude steer: ON` or `OFF` (#310, #318).
- `push_config.py` waits up to 60 s, not 15 s, for the Codex daemon to answer after
  `zab service install`, before it reports `codex:connection: daemon unavailable` (#386). Its
  `--dry-run` prints one line per VM naming each remote command and file; `--dry-run
  --verbose` prints the old full output (#380).
- `zab doctor`'s allowlist check resolves `allow_emails` as the bridge does, so it passes exactly
  when the bridge would admit anyone (the VM's participant); otherwise it says why (not joined
  yet, or the address is hidden from members). A rollout to a VM whose participant hasn't joined
  Zulip yet reads `ok (owner+sign-in pending)` and exits 0, instead of failing, and the admin
  server's `status.py` reads `active, owner+sign-in pending` for it (#401, #402).
- `zab status --json` reports `last_activity`, the newest message, held message or turn (idle
  stop's measure); the admin server's `status.py --json` shows it in UTC for VMs on this
  release, and null for 0.2.3 or older (#320).

**The admin server** (`docs/ADMIN.md`; for organizers, `docs/ORGANIZERS.md`, #390)

- All administration of a workshop goes through its own Zulip admin bot, with plans,
  approvals and a hash-chained audit log, on a server in the workshop's account that holds
  the keys; the coding agents can't reach it (#267). In order of the stages of ADMIN §8.1:
  - **the core:** the `admin.toml` loader, one bot per workshop and a global bot (#321); the
    command grammar (#323); each command's argument lists and plan hash (#333); plans and
    approvals, bound to the bot, with typed phrases, two approvers for destructive actions and
    a veto (#339); the bots' queues, routing, strangers and startup checks (#344); plans with
    `zform` approval buttons (`✅ Approve`, `❌ Reject`) and `!status` (#346, #366); `!console`
    answers that the console isn't built yet (stage 5);
    the runner, which applies approved plans with scrubbed progress and a lock per workshop
    (#353, #354); compact plans with a status table (#380); the audit log's hash chain and the
    output scrubber (#319, #349);
  - **the scripts it runs:** `roster_import.py` (#317); `launch.py` and `teardown.py` select
    only tagged instances, with `--only` and `--spares-file` (#316); `power.py` start and stop
    (#328); `status.py --json` and `--tag`, and `--no-rebind` for provisioning (#320);
    `protect.py` reads EC2 back, `teardown.py` retries terminations EC2 refuses, and no
    `!teardown` is planned within 5 minutes of a `!protect` (#382);
  - **the server:** its users, units, IMDS rule and role policy (#329); `deploy.sh`, which
    installs only a signed release tag after showing the reviewed diff, with hashed wheels and
    a self-check (#338); encrypted backups and recovery (#373);
  - **the end of a workshop:** `!uninstall`, `!final-sync`, `!export`, `!teardown` and
    `!deactivate-bots`, in that order: a sync counts only after the uninstall, so no agent adds
    unsynced work, and destructive steps need two approvers (#360, #367). Exports are re-packed
    into regular files and directories in a sandboxed, socket-activated unit with no network
    and no keys; symlinks are listed in `SYMLINKS.txt`, and names Windows can't take are
    renamed and listed in `RENAMED.txt` (#383, #384);
  - **the waker on the server:** it starts VMs only through `zab-admin-starter`, a start-only
    helper that checks each request (#343, #350); `!waker on|off` and each workshop's alerts
    channel (#362); the global admins are alerted when a VM is woken with no matching Zulip
    message, or when the waker starts a VM that isn't opted in (#391);
  - **moving a fleet launched before its server onto it:** `stage_server.py`, `join_server.py`
    and `move_bots.py`, and the cutover runbook, ADMIN §8.4 (#364, #365).
- The server's role can no longer launch an instance that attaches an existing network
  interface. A new deny on `network-interface/eni-*` for `RunInstances` keeps a compromised
  server from taking another service's private address and security groups. The interface a
  launch creates is unaffected. A13 probes it (#356, #414).
- The provisioner is a Zulip **Moderator** (`zab-provisioner`): it binds roster rows to users by
  e-mail wherever a user's visibility includes moderators; a Member can't see hidden addresses
  (VERIFY V5, #397). Two limits remain (ORGANIZERS §3.1, §3.3): a participant whose
  visibility is "Admins only" or "Nobody" can't be bound, and `!roster import` refuses e-mail
  changes and removals while any human's address is hidden that way. `move_bots.py` finds the
  provisioner by its user ID, never by e-mail, and `zulip_provision.py --deactivate` finds a bot
  that Zulip's bulk user listing leaves out by its own e-mail (#396, #398).
- The waker's starter client reads a refusal the starter sent before closing, instead of raising
  a broken pipe (#387, #399).
- The waker no longer misses a message sent while it restarts (each `!waker on|off`, a deploy, a
  reboot) or while Zulip has dropped its queue: after each registration it catches up on each
  bot's messages since the last one it handled, at most 100 and 5 minutes back, through the same
  checks as live ones, best effort (4 tries). A message sent well before (31 s) the waker last
  saw the VM up wakes nothing, nor does one sent while the bot wasn't opted in (#403, #405).
  - **Rollout note:** on the first start of this version no bot has a mark yet, so each catches
    up on its last 5 minutes (since the config's write, if that is later). A VM idle-stopped in
    those minutes, after its bridge answered a command such as `!status`, can be woken once for
    it; idle stop takes it down again (ADMIN §8.4).
- `docs/BOOTSTRAP.md`: the ordered checklist for bootstrapping a production admin server, from
  the laptop's signing key and the server's AWS resources to `deploy.sh --bootstrap`, with a
  refresh of the SSH rule from the laptop's current address and a read-back of the group's rules
  (#404, #407).
- The admin end-to-end suite on a test rig, `tests/e2e/admin/`: A1–A10, A12–A15, A18 and A19
  (#363, #368, #377, #381, #385, #392). A8 and A18 wait for the bridge's `!status` answer after
  the wake, not its `!login` hint, which a VM just booted may leave out (#408).

## 0.2.3 — 2026-10-15

- A turn begun while the bridge is starting is no longer ended as "⏹ interrupted by bridge
  restart" (Claude) or "Warning: stored turn no longer active." (Codex), with its answer
  dropped. That hit the first message of a new topic sent while a VM was booting, for example
  the one that woke it, or during a rollout's restart. Each session now takes its startup and
  reconnect recovery snapshot in its own queue, so a turn it has already begun is in that
  snapshot (#303).
- A Claude turn that loses the CLI's OAuth refresh race ("another Claude Code process is
  refreshing it"), as a VM's first turns can after a long stop, is retried automatically, up to
  twice and 20–30 s apart, when it hasn't produced anything yet. It is no longer reported as
  "This agent isn't connected to your Claude subscription yet: send me !login …"; if every try
  loses, the message says to send it again in a minute (#302).
- Waker: every owner message in a channel that waited for the wake gets its own ⏰, not just
  the newest. The ⏰ comes from the bot the message mentions; an unmentioned one gets the bot of
  the latest earlier mention in its topic among the messages of the same wake, else the first
  configured bot (Codex). DMs still get one "Starting your VM" notice per wake. httpx logs only
  warnings, not every long poll. Known limitation: an unmentioned message in a topic where
  Claude has a session, with no mention of Claude in that topic among the messages of the same
  wake, gets its ⏰ from Codex, although Claude answers it; the waker can't see sessions
  (#301).

## 0.2.2 — 2026-10-14

- `zab history`: agents read other topics and earlier conversations read-only, as their own
  bot (`ZAB_BOT` in both backends' shells); the instructions send them there and away from
  the bridge's zuliprc files (#248).
- Lean: one shared, read-only Mathlib per VM. `lean-project` links projects to it in seconds
  and megabytes; `push_config --lean-shared` converts a VM, `--lean-reclaim report|apply`
  frees private copies; new topics link committed projects through a worktree hook
  (`[bridge] worktree_post_create`, #205). The agent instructions also tell Codex to stop its
  own idle Lean servers (#249; zab itself doesn't enforce this yet).
- `!vm`: one line per resource (CPU, memory and disk; sizes in GB), each with a
  green-to-red bar, then a status line (turns, uptime, sign-ins, version). `!usage`: its limit
  bars use the same green-to-red function, and its VM line reads
  `VM: CPU …% · memory …% · disk …%` (#204).
- Claude commits carry exactly one author, the bot, without a Co-Authored-By trailer (#214).
- `!login` sent while a backend is still starting waits for it instead of failing.
- After a Zulip outage longer than the event queue's lifetime, the running bridge posts the
  answers it couldn't deliver and answers the messages sent during the outage, without a
  restart. A failed status refresh no longer puts the session in `error`, a status message
  never shows a raw state word, and a turn finished during startup is settled once.
- Idle stop: the VM stays up for a missing database, a Codex turn in the daemon, a rollout
  hold or a recent login; a turn's age never stops it, and a detached `running` row over
  24 hours with no recorded process is named as possibly stale in the verdict; the minimum
  is 10 minutes (#236).
- Fork groundwork: `WorkspaceManager.fork_base` and Claude's `fork_session` (#202); the
  `!fork` command itself is not in this release.
- The central waker takes its workshop tag from its config (`push_waker --workshop`).
- The central waker can start VMs in another AWS account through an assumed role
  (`push_waker --assume-role ARN`, undone by `--no-assume-role`); `push_waker --check` shows
  the identity and dry-runs a start per opted-in VM (#207).
- File server, deployed separately on the files host (#256): a browser gets rendered Markdown
  with KaTeX math and highlighted source with `#L42` line anchors; `?raw=1` returns the
  file's bytes.
- Workshop tooling: `build_ami.py --tag`, a repeatable `--tag` and `--ssh-from` for
  `launch.py`, and the end-to-end suite (`tests/e2e`, #263).

## 0.2.1 — 2026-10-12

- Fix Codex session start/resume failing with "Value after * must be an iterable,
  not NoneType" when the Codex config sets no shell-environment exclusions.

## 0.2.0 — 2026-10-12

- Startup catch-up for new topics and DMs, with expiry and addressing checks.
- The wake engine, central waker configuration/service/deployment, and idle-stop tooling.
- Listener liveness watchdog, stale-listener diagnostics, VM commands and usage reports.
- Per-bot commit identities, status display, and the idle Codex-daemon migration restart.
- Disk warnings, updated workshop instructions and the larger default disk.
