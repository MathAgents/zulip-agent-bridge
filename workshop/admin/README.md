# Workshop admin scripts

The admin bot runs these scripts on the admin server, one plan at a time
([`docs/ORGANIZERS.md`](../../docs/ORGANIZERS.md), the organizers' runbook;
[`docs/ADMIN.md`](../../docs/ADMIN.md) §3, the design). A deployer runs them by hand, from a laptop,
when the bot can't: that is the manual path, the fallback (ORGANIZERS §7), and the whole path for a
fleet run without a server. The scripts run with `uv run python …`, from a checkout of the release,
outside any synced folder (Dropbox, iCloud Drive, OneDrive, Google Drive): `out/` holds the bots'
API keys and the pinned `known_hosts`, and a sync client would copy the keys off the machine. They
are standalone (not part of the `zab` package), idempotent, and never print an API key. Everything
they write that is personal or secret goes to `out/` (`--out-dir`, by default `workshop/admin/out/`,
git-ignored) or back into `roster.csv` (kept out of git, §4).

> **Your deployment's values.** The scripts' defaults are one deployment's, the MathAgents
> workshops', for its hand runs. The admin bot passes each of them from `admin.toml` (ADMIN §2.1),
> and never relies on a default. A hand run must pass yours too:
>
> | Flag | Scripts | Default | Yours |
> |---|---|---|---|
> | `--org` | `provision_repos.py`, `roster_import.py` | `MathAgents` | the workshop's `github_org` |
> | `--repo-owner` | `zulip_provision.py` | `MathAgents` | the same organization |
> | `--refserve-url` | `push_config.py`, `zulip_provision.py` | `https://files.mathagents.org` | the workshop's `refserve_url`; `''` leaves file links off, and "Start here" names no file host |
> | `--refserve-owner ORG` | `push_config.py`, with a release | `MathAgents` | the workshop's `github_org`, the organization the files host serves (#693) |
> | `--gifts-step TEXT` | `zulip_provision.py` | `GIFTS_STEP` (any Claude Max and ChatGPT Pro gifts) | the workshop's `gifts_step`, if it has one (ADMIN §2.1) |
> | `--mention-after-s SECONDS` | `push_config.py`, with a release | `120` | the workshop's `mention_after_s` (ADMIN §2.1) |
> | `--tag KEY=VALUE`, repeatable | `status.py`, `roster_import.py`, `roster_sync.py`, `push_waker.py --config-dir` and the scripts of `workshop/aws/` | none: required (#808); `push_waker.py`'s, `workshop=` its `--workshop` | `workshop=<ws>` and `zab-scope=<SCOPE>`, and each of `[global] tags` |
> | `--region` | `roster_import.py`, `roster_sync.py` and the scripts of `workshop/aws/`; `push_waker.py --config-dir`, which requires it | none: required (#808) | the workshop's region |
> | `--workshop` | `push_waker.py`, which requires it with `--config-dir` | `nt-agents-2026` | the workshop's `name` |
>
> **The files host has no default organization:** it serves the one its `ZAB_FILES_ORG` names
> ([`workshop/files/README.md`](../files/README.md), §3), which is `--refserve-owner`'s. The
> bridges publish the snapshots that file links open only for repositories of
> `--refserve-owner`'s organization: with another one than the files host's, they publish
> nothing it can serve.

**The order** (every step is idempotent, and every step after the roster takes `--only <slug>`;
after a failure, fix the row and rerun the same command). The admin bot's launch day is the same,
through its commands (ORGANIZERS §3):

1. **The roster** (§4): `roster_sync.py --sync` from the workshop's participants' channel (§4a), or
   the organizers' CSV through `roster_import.py` (§5);
2. `launch.py` ([`workshop/aws/README.md`](../aws/README.md)): one VM per roster row, and the
   spares;
3. `scan_hosts.py` (§0): pin every VM's host key;
4. `zulip_provision.py --no-rebind --hold` (§1): bots, their zuliprc files, and sandboxes with only
   the bots in them; nothing a participant sees;
5. `provision_repos.py --no-rebind` (§1b): the repositories, deploy keys and clones;
6. **the waker** (§9), before idle stop, so that no VM ever stops without a way to wake it;
7. `push_config.py --wheel … --lean-shared --idle-stop 60` (§2, §8): the release, the bridge's
   config and services, the shared Mathlib (§2.4), and idle stop last;
8. `status.py` (§3);
9. `power.py --stop --all --spares` ([`workshop/aws/README.md`](../aws/README.md), "Stopping and
   starting the fleet: power.py"), until the first morning: idle stop powers the VMs off anyway,
   but a spare never stops by itself (ORGANIZERS §3.7);
10. on the workshop's first morning, `power.py --start --all --spares`; then
    `zulip_provision.py --no-rebind` without `--hold`, which releases the sandboxes; then the
    waker again (§9), for the Zulip IDs it records; and
    `provision_repos.py --no-rebind --invites-only`, which sends the repository invitations
    (ORGANIZERS §3.8). At the breaks, the same three again, for the participants who joined or
    added a GitHub login since.

**Prerequisites.** Two cases, by who made the fleet.

**A fleet the admin server made,** run by hand while the bot can't (ORGANIZERS §7, §8.2):

- **The roster and `out/`,** from the latest backup, decrypted as
  [`workshop/adminserver/README.md`](../adminserver/README.md)'s "Backups and recovery" says: the
  workshop's `ws/<ws>/roster.csv` and `ws/<ws>/out/`, with the bots' zuliprcs, `known_hosts` and
  `spares.json`. Pass them wherever a script takes them: `--roster`; `--out-dir <out>`;
  `--known-hosts <out>/known_hosts`; `--spares-file <out>/spares.json`. The commands below show the
  defaults instead.
- **The provisioner's zuliprc,** `zab-provisioner`'s, from your sealed secrets bundle (BOOTSTRAP
  §14, "Open it"), for `--zuliprc`. The provisioner owns every participant bot (ADMIN §1.5), and
  `GET /bots` lists only its caller's bots: with any other key, `zulip_provision.py` finds none of
  them, its dry run says `would create`, its run fails on names that exist already, and
  `--deactivate` reports each bot as `not among the provisioner's active bots`.
- **The break-glass key,** your dedicated key, `~/.ssh/zab-deployer` (BOOTSTRAP §2.1), which every
  VM got for `ubuntu` at its first boot (`admin_keys`; ADMIN §1.7). Run the scripts in BOOTSTRAP
  §2.1's terminal, whose agent holds it: the key has a passphrase, which ssh can't ask for under
  `BatchMode=yes`. Also set `ZAB_SSH_IDENTITY=~/.ssh/zab-deployer`, so that every script that
  connects to the VMs uses that key alone. The server's own fleet key never leaves the server.
- **The fleet account's AWS profile,** `AWS_PROFILE=<profile>`, for `status.py`, `roster_import.py`,
  `roster_sync.py` and the scripts of `workshop/aws/`; and the server's GitHub token, from the same
  bundle, as `GH_TOKEN` (§1b).
- **Don't mix the two paths.** What you change by hand is in your copy, not the server's: tell the
  organizers which rows are yours, and make the server's copy current again before they use the bot
  for those rows (ORGANIZERS §7).

**A fleet made by hand,** from a laptop, with no server:

- **The roster** you launched with, and `out/` (by default `workshop/admin/out/`).
- **The bots' owner's zuliprc.** A bot belongs to the user whose key created it, and Zulip lets it
  post wherever its owner can, so a participant's agent could post in every private channel that
  owner is in. Make the bots with a dedicated provisioning account, a Moderator such as BOOTSTRAP
  §5.1's `zab-provisioner`, never with your own key. Bots made with your own key can be given to
  that account with `move_bots.py --to provisioner`, a dry run first (its docstring; ADMIN §1.5,
  §8.4), with an organization administrator's or organization owner's key: Zulip Cloud refuses a
  bot's owner change to anyone else, the bot's owner included (#758). Bots made in Zulip's web UI
  are reused only if the key's user owns them.
- **SSH as `ubuntu`** to every VM, with the key `launch.py` gave them (`--key-name`, `--admin-key`),
  loaded in an `ssh-agent` of this terminal's own that holds no other key, never your session's
  (BOOTSTRAP §2.1), and named by `ZAB_SSH_IDENTITY` to use it alone. A key file without a
  passphrase may be named by `ZAB_SSH_IDENTITY` alone.

**Either way:**

- `roster.csv` in the §4 format, with `ip` filled in by `workshop/aws/launch.py`. The scripts
  connect to the row's address, never its `host` (the alias `ws-<slug>` resolves only through your own
  `~/.ssh/config`), and they refuse a roster in which two rows share a login, e-mail, host,
  instance, IP or Zulip id, since that would put one person's keys on another's VM; only rows
  that both have an `instance` (below) may share an IP, the address their VMs once had.
- **A row with an `instance`** (#917), as every row launched since has: every command below that
  connects to the VMs needs `--region` and `--scope-tag` added, and `uv run --with boto3`, or it
  is refused before it reaches one; `status.py` alone takes neither option, but the scope as
  `--tag` and the regions from the roster (§3). Its VM has no Elastic IP, and AWS gives it another
  address at each start. Each script that connects reads that address from EC2 before it
  connects (`DescribeInstances` of the workshop's scope: `--region` and `--scope-tag
  KEY=VALUE`, repeatable, which the admin bot passes, with boto3 and a credential, as for
  `status.py`), checks that the VM there carries the row's `participant` tag (or a spare's),
  and pins its host key under the instance ID (`HostKeyAlias`, `CheckHostIP=no`), never under
  the address. `push_config.py`, `final_sync.py`, `trust_fix.py`, `provision_repos.py`,
  `collect_exports.py`, `join_server.py` and `scan_hosts.py` read EC2 again when a VM is needed and
  the latest read is over a minute old (#1410). The first four do so too when a VM they haven't
  logged in to yet refuses the connection or shows another key: one stopped and started since is
  then tried at its new address, after the same checks, with a note saying
  `ssh: its VM is at … now, no longer at …`. `status.py` reads the addresses once, before it
  connects: a VM restarted since is tried at the address it lost. A row without one, launched before, is
  reached at its `ip`, its Elastic IP, and
  needs none of this. A dry run of `push_config.py` or `collect_exports.py` connects to nothing,
  and reads no address.
- The scripts run `ssh` and `scp` non-interactively (`BatchMode=yes`), so a key with a passphrase
  must be in `ssh-agent`. Agent forwarding is always off, and so is X11 forwarding
  (`ForwardAgent=no`, `ForwardX11=no`). They read no ssh config file, neither `~/.ssh/config`
  nor the system's (`-F /dev/null`, #1445): a proxy, a key or an agent set there doesn't apply.
  The key is `ZAB_SSH_IDENTITY`'s, or else the agent's (`SSH_AUTH_SOCK`; for an agent named by
  `IdentityAgent` in your file, set that variable to its socket, but only where it holds no other
  key, BOOTSTRAP §2.1) and your default key files (`~/.ssh/id_ed25519` and the like).
  While a command is silent, ssh asks the VM for an answer every 30 s, so that no NAT or firewall
  drops the session, and ends it when the VM has given none for 5 minutes (`ServerAliveInterval`,
  `ServerAliveCountMax`; #1445).
- The VMs' host keys recorded once with `scan_hosts.py` (§0): every later connection pins them
  (`StrictHostKeyChecking=yes` against that `known_hosts` alone). An
  `ssh` by hand to a VM takes the same options: `-F /dev/null`, and
  `-o GlobalKnownHostsFile=/dev/null` beside that file, since ssh would else take a key from
  `/etc/ssh/ssh_known_hosts` too.
- **A failed connect is tried again, to a VM that answered earlier in the run** (#1009).
  `push_config.py`, `final_sync.py`, `trust_fix.py` and `provision_repos.py` try an `ssh` or
  `scp` whose TCP connect failed (exit 255 with ssh's `ssh: connect to host … port 22:
  Connection timed out`, `Connection refused` or `No route to host` alone, nothing on stdout)
  twice more, 5 s and then 15 s later. ssh gives up on a connect after 15 s
  (`ConnectTimeout=15`), so the third try begins about 50 s after the first, and a call to a
  VM that stays dark fails after up to about 65 s (three tries of up to 15 s, and the two
  waits), not 15 s; later calls to it fail at once. An exit 255 once the connection is up, a
  connection cut mid-command among them, fails at once: it is not sent again, unless the
  command itself printed ssh's connect line as all its stderr, which none of these scripts'
  commands do. A VM that hasn't answered in the run (stopped, or a wrong address) fails at its
  first try with no wait, as before, and so does one whose three tries failed, until it
  answers again. A retry that connects is noted in the VM's row
  (`note: ssh: connected on try 2 (try 1 began 09:31:05Z: Connection timed out)`), or on stderr
  where the table has no notes; a failed connect says when it began, UTC (`(began 09:31:05Z)`,
  or `(3 tries from 09:30:12Z)`), to match with the VM's journal. `status.py` doesn't retry.

## 0. `scan_hosts.py`, once, right after the launch

```bash
uv run python workshop/admin/scan_hosts.py --roster roster.csv
```

Runs `ssh-keyscan` against every `ip` and checks each ed25519 key's `SHA256:` fingerprint
against the row's `host_keys`: the fingerprints cloud-init printed to the instance's console at
first boot, which `launch.py` read and recorded. Only a matching key goes into `out/known_hosts`
(git-ignored), so **you compare nothing by hand**; a key that is not among them is refused as
`MISMATCH`, even with `--replace` (whatever answered on that address is not the VM: stop and
look). A row without `host_keys` (a VM launched before the column, or one stopped before
`launch.py` read its console: cloud-init prints the block once per instance, so after a stop and
start it is gone for good) is recorded with a warning and reads `unverified`. A VM that holds no
work yet is best relaunched, in the region its row records and with that region's credential:
`teardown.py --region <its region> --tag workshop=<ws> --tag zab-scope=<SCOPE> --roster roster.csv
--spares-file out/spares.json --only <slug>` (`workshop/aws/README.md`), with one `--tag` more for
each other tag of the server's `[global] tags`, whose `--roster` refuses
the run, nothing ended, when another row names that VM, and clears the row's `ip` and `instance`;
then clear its `host` and `host_keys` (keep `region`), `launch.py --only <slug>` with the launch's
flags, and scan again. Otherwise
compare the key with `aws ec2 get-console-output --latest --instance-id … --output text`,
between the `BEGIN SSH HOST KEY FINGERPRINTS` markers, or accept it knowingly: it was trusted on
first use. A key that differs from the one already in `known_hosts` is refused unless
`--replace` is given (a reinstalled VM; anything else is a reason to stop and look).

A row with an `instance` (#917) is scanned at the address EC2 shows for its VM, and its key
recorded under the instance ID; add `--region R --scope-tag KEY=VALUE …` (and `uv run --with
boto3`). **`--rekey`**, for a fleet launched before #917, names each row's VM by its instance
with no new trust: for each row without an `instance`, the live VM of the scope at its `ip` (its
Elastic IP, tagged as the row's participant) gives the row its `instance`, and the key pinned at
that address is recorded under the instance too; nothing is scanned. A row whose address has no
such VM is refused and left as it was, and so is a row whose address a spare holds, a row
recorded in another region than `--region` (#1411), a row whose `ip`, `instance`, `region` or
`host_keys` changed in the file while it ran (a hand-over, a launch.py run),
or whose pin the console's fingerprints contradict (`MISMATCH`). A spare's address may be a
stale `ip`, one AWS gave the spare since (#1484): a spare handed over by hand before #917 is
named as ORGANIZERS §7.2 names one now (its `instance` and `host_keys` from `out/spares.json`),
then scanned without `--rekey`. It is for a VM that is to lose its Elastic IP, before it does: a
row named by that address couldn't be reached afterwards. The VMs launched before #917 keep theirs
until they end (decided Dec 23), so they don't need it. `known_hosts` is written first, then the
roster. When that first write fails, a scan's or `--rekey`'s, or the file's lock can't be taken (one
that another run holds is waited for), the run says `known_hosts NOT written` and why, records no
key, leaves the roster as it is and exits 1. After the roster's save, `--rekey` takes back the pins
of the rows that save left out; when it can't, it names each such row with the command that removes
its pin (`sed -i.bak …`): run it, as SSH would use that pin for a row that names the instance.

## 1. `zulip_provision.py`

```bash
# before the workshop: bots, zuliprc files, bots-only sandboxes; nothing a participant sees
uv run python workshop/admin/zulip_provision.py --roster roster.csv --zuliprc provisioner.zuliprc --no-rebind --hold --dry-run
uv run python workshop/admin/zulip_provision.py --roster roster.csv --zuliprc provisioner.zuliprc --no-rebind --hold
# the first morning: everything below
uv run python workshop/admin/zulip_provision.py --roster roster.csv --zuliprc provisioner.zuliprc --no-rebind --dry-run
uv run python workshop/admin/zulip_provision.py --roster roster.csv --zuliprc provisioner.zuliprc --no-rebind
```

`--no-rebind`, as the admin bot passes it (§1b, below), keeps the `zulip_user_id` of a row that
`roster_sync.py` linked by its ID: its e-mail may be a placeholder that matches nobody, and
without the flag the run clears the ID, so the participant's bots no longer recognize them.

**Prerequisite, before any invitation goes out:** the organization's default for *Who can
access user's email address* is *Admins, moderators and members*; *Everyone* works too
(BOOTSTRAP §5.2; SPEC §5.2).
Until a row has a `zulip_user_id`, each bot recognizes its participant by `allow_emails`,
matched against the address Zulip shows the bot, which is a member, and the provisioner, a
Moderator, binds each row by that address. Under a stricter default a participant who joins
later shows the bot a synthetic address, and their own bots ignore their `!login`. The setting
is the default for accounts created afterwards; users who joined earlier keep their own, but
this script records their `zulip_user_id`, which `push_config.py` renders into `allow_user_ids`,
so they are covered unless their address is hidden from the provisioning key (ORGANIZERS §3.3).
From then on `push_config.py` writes the ID alone, and `push_waker.py` too: the address finds
the participant once, and from the first push after the ID is recorded it admits nobody (#1459).

**With `--hold`** the script does steps 1 and 2 below and creates each sandbox with **only the
two bots** subscribed and a neutral description ("Your workshop sandbox. Instructions will be
posted here on the first morning of the workshop."). It subscribes no participant and posts no
"Start here"; the table says `held`, and the roster changes only in `zulip_user_id` and
`zulip_channel_id`. Participants must not see instructions or talk to agents before the
workshop, when their sign-in gifts arrive. A later run without `--hold` releases everything: the
participant joins the sandbox and administers it, the description and "Start here" follow, once.
With `--hold`, an existing channel keeps its description (only a new one gets the neutral text),
so a `--hold` run after a full one takes nothing back.

**Without `--hold`**, for each participant it:

1. looks their Zulip user up by the roster **e-mail** alone (Zulip verified it at signup). Not
   having joined yet is normal: the organizers invite them in Zulip (step 4). The self-reported
   **GitHub** custom profile field (BOOTSTRAP §5.7) never binds a user; it is only reported, as
   a warning (`provision_repos.py` reads it for the repository invitation). A Zulip user matched
   by two rows is bound to neither, and its rows get nothing provisioned until the roster is
   fixed;
2. creates the generic bots `Codex · <slug>` and `Claude · <slug>` (reusing existing ones, also
   ones named with the login's capitals from before slugs), with `POST /api/v1/bots`, and writes
   `out/<slug>/codex.zuliprc` and `out/<slug>/claude.zuliprc` (0600, in a 0700 directory).
   Slugs keep bot names unique, so mentions stay unambiguous (SPEC §4.5). The bots are owned by
   their creator, the provisioning account; each VM's config allows only the participant
   (`allow_emails`, then `allow_user_ids` alone; SPEC §5.2, #1459), so nobody else, the
   organizers included, spends the participant's subscriptions;
3. creates the private channel `<slug>-sandbox`, with shared history, with both bots, and the
   participant if they are already a user, subscribed. **The key's user is not subscribed**, but the
   channel lets it add subscribers (`can_add_subscribers_group` = that user), which Zulip requires
   for subscribing the participant once they have joined and for repairing its membership on a
   rerun. The participant administers it (`can_administer_channel_group`): they invite
   collaborators, who see its whole history, and may make it public or change its history. A sandbox
   created before they joined is handed over on their first run as a member, the run that records
   `zulip_invite = joined`: they join its administrators, and protected history becomes shared.
   Later runs never change its administrators, history or privacy. A public sandbox is reconciled
   like a private one, and the roster's `zulip_channel_id` finds a renamed one. An archived one is
   not found, and recreating it fails with "already exists" (archived channels keep their names):
   unarchive it, or leave the row's note alone. The description carries the workshop steps;
4. reports a participant who has not joined as `not on Zulip` under `invite`, with a line
   after the table, `<slug>: not on Zulip: invite <e-mail> in Zulip (…)`. It sends **no
   invitation** (#628): the organizers invite each participant in Zulip, with the
   participants' channel ticked (`docs/ORGANIZERS.md` §1.5), and a rerun binds them once they
   have joined. A participant who joined but hides their address from the key is reported the
   same way (`docs/ORGANIZERS.md` §3.3).
   It is not a failure;
5. has the participant's Claude bot post the steps in a **"Start here"** topic, once (#709): the
   gifts (`--gifts-step`, or `GIFTS_STEP`), then signing in to Claude and ChatGPT; device code
   sign-in for Codex in ChatGPT's settings; `!login` in a direct message to each bot, with how
   each agent's sign-in goes (Claude's code is pasted back into the DM, Codex's is typed at its
   link). There and in the channel description the two bot names are links that open a direct
   message with each bot (`#narrow/dm/<bot id>-<name>`). Last come the repository `<org>/<slug>`
   (`--repo-owner`), with the participant's GitHub username in their Zulip profile's GitHub field
   to see it, and that links to files on the file server (`--refserve-url`'s host) open that copy
   of the repository to anyone who has them (SPEC §10.7).

It fills `zulip_user_id`, `zulip_invite` (`joined`) and `zulip_channel_id` in the roster. `--only
SLUG` limits the run; `--regenerate-keys` rotates the keys of the existing bots of every row
it takes, the whole roster without `--only`, and of no other bot. After a compromise, or a
suspected deployer key, `regenerate_bots.py` gives every bot the provisioner owns a new key
instead, the admin bots aside, with no roster; then a run without `--regenerate-keys`, the bot's
`!provision zulip all`, writes the rows' new keys to `out/` (BOOTSTRAP §13.3 step 6, §17 step 7;
#1489). `check_keys.py`, on the server, then says which rows' copies of a key (in `out/`, the
waker's, the VM's) aren't the one Zulip gives now; it changes nothing and prints no key. Rows marked `warning:` in the table succeeded; read the warning anyway. Rerun it any time: everything is idempotent, and a
participant who joined meanwhile is reported as `joined`. For a late joiner, rerun it with `--only
<slug>`, then `provision_repos.py --only <slug>`. Zulip's API rate limit (HTTP 429) is retried
automatically, here and in `provision_repos.py`: a run may pause for up to a minute or so (`zulip:
rate limited, waiting … s` on stderr).

A sandbox that doesn't let the key's user add subscribers is reported for its row: set "Who
can subscribe others" to include that user in the channel's settings, or delete the channel,
and rerun.

**`--deactivate`** deactivates the workshop's bots (§7.3); with `--only SLUG` (repeatable),
only those participants' bots. Their keys stop working while they are deactivated, and a
reactivation revives every copy of them. It uses `DELETE /bots/{id}`:
`DELETE /users/{id}` refuses bots with "No such user".

**Bot endpoints** (shapes read from Zulip's `zerver/views/users.py`, `get_bots_backend` and
`add_bot_backend`): `GET /bots` lists the bots with `username` (e-mail) and `api_key` but no id,
and `POST /bots` returns `user_id` and `api_key` but no e-mail; the script fills the gaps from
`GET /users` and `GET /users/{id}` and never writes a zuliprc with an empty `email=`.
`GET /bots` lists only the bots of the key's user: a bot made in Zulip's web UI is reused, by
name, only if that user owns it ("Prerequisites").

## 1b. `provision_repos.py`: the participants' repositories, before `push_config.py`

```bash
export GH_TOKEN=…   # or `gh auth login`; the script also asks `gh auth token`
uv run python workshop/admin/provision_repos.py --roster roster.csv --zuliprc provisioner.zuliprc --org <org> --no-rebind --dry-run
uv run python workshop/admin/provision_repos.py --roster roster.csv --zuliprc provisioner.zuliprc --org <org> --no-rebind
```

For each participant row, the script uses the row's `slug`, or its `github` login in a roster
without slugs, as the repository name; that name must match what `launch.py` recorded on the VM.
It then:

1. creates the private repository `<org>/<slug>` (unless it exists, and refuses an existing
   one that is public) and pushes `workshop/template/` as its first commit (unless the repository
   already has commits);
2. checks over SSH, as `ubuntu`, that the VM's own record names this participant;
3. generates the deploy key `~/.ssh/zab_<slug>` on the VM, as `agent`, and registers its public
   half on the repository with write access (unless it is already there);
4. runs `zab setup-repo <org>/<slug> --yes` on the VM, as `agent`. That sets up the SSH
   alias, clones to `~/work/<slug>`, records the checkout for `zab preflight`, and test-pushes a
   branch, which it deletes again. A clone or a test push that GitHub refuses, as it may while it
   doesn't know the new key yet, is tried again for about half a minute (#1718), if the VM's zab
   has the change: before a workshop's first rollout, that is the image's zab. A row that fails
   quotes the line in which git, ssh or GitHub says why: `FAILED: setup-repo: zab setup-repo: git
   clone failed (6 tries in 31 s): git@github.com: Permission denied (publickey).` One that says
   `… has no git index (an unfinished clone, or nothing added yet)` names a directory on the VM. An
   earlier clone, cut short, may have left it, or someone may have begun to work there (`git init`,
   `git clone --no-checkout`). The script removes nothing there: look at it,
   move it away, or remove it if nothing in it is needed, and run the script again;
5. invites the participant to **their own repository** as its **admin** (#714: they add
   collaborators, and may transfer or delete it), unless the login is already an admin (an
   organization owner is one too) or has an open invitation. A collaborator with less is
   raised to admin, and so is an open invitation (`PATCH /repos/{owner}/{repo}/invitations/{id}`):
   the row says `collaborator; raised to admin` or `pending; raised to admin`. The login is the
   "GitHub" custom profile
   field of the participant's Zulip user (the row's `zulip_user_id`), read with the key of
   `--zuliprc`; the roster's `github` is used only while that field is empty, as a
   manual override. It is self-reported (a typo is the participant's): the script checks its
   syntax, looks it up on GitHub (`unknown login` otherwise) and invites nobody for a login two
   rows claim. When the login changed since the last run, the old login's invitation is
   withdrawn and its access removed first. There are no organization invitations.

The roster gets `repo` (`<org>/<slug>`), `repo_status`, `github` (the login) and
`github_invite` (`invited`, `pending`, `collaborator`, which means admin, `no login in Zulip`,
`not on Zulip yet`, `unknown login`, …). A failed invitation is reported but does not fail the row. Reruns are
safe: they only redo what is missing and re-test the push; **rerun during the workshop** to
invite logins participants added to Zulip since. `--only SLUG` limits the run; `--no-invite`
skips step 5 and needs no zuliprc. `--dry-run` reads GitHub and Zulip and runs the owner check,
and changes nothing. If you replace one manual override in `github` with another by hand, the
script cannot know the old one: remove it on GitHub (repository Settings → Collaborators).
Emptying the Zulip GitHub field does **not** revoke access: the row's `github`, the last login
recorded, is then the fallback. To take access away, put the right login in the field (the old
one is removed on the next run), or clear both the field and the row's `github` and remove the
collaborator on GitHub by hand. A row without `zulip_user_id` (someone who joined after
`zulip_provision.py` ran) is bound by its roster e-mail, so this script alone invites late
joiners; the next `zulip_provision.py` run records the id.

**`--no-rebind`** (both scripts; the admin bot always passes it, docs/ADMIN.md §2.4): identity never
moves on its own. `zulip_provision.py` never replaces or clears a recorded `zulip_user_id`; a row
whose e-mail now matches another user, or none, is left untouched and reported (`binding changed:
refused`, exit 1; with the bot's `--refused FILE`, a dry run doesn't fail for refused rows while
another row is left, and the apply skips them all; any other note still fails it, #1489). For a
row whose e-mail another user has now, a line after `zulip_provision.py`'s table names the row,
its recorded ID and the other user's; and an apply names the rows it bound that have a VM. Until
each such row's next rollout and next `!waker on`, its bots and waker may still admit whoever
holds its e-mail (#1459; ORGANIZERS §3.3 gives the sequence that writes the ID).
`provision_repos.py` never removes a previous login that has access: it withdraws
only that login's pending invitations, checks its permission again, and reports a row whose old
login has access (`login changed: refused`), keeping it in the roster. A rebind is done by hand.
With or without the flag, `zulip_provision.py --only` never binds a user whose id another row of the
roster records, and a `zulip_user_id` that is not ASCII digits refuses the run (`0101` is user 101).
With or without it, too, a recorded id that `GET /users` leaves out is read from `GET /users/{id}`
(#1093, #1449), the other rows' too under `--only`. With the flag, a row is then decided as a whole
run would decide it (#1218); without it, `--only` refuses a row whose e-mail is now that of a user
another row records, whom a whole run binds to it.
`zulip_provision.py --repo-owner ORG` names the owner of a roster `repo` given without one in "Start
here": pass your organization (the box at the top).

**Invitations only, during the workshop** (`--invites-only`):

```bash
uv run python workshop/admin/provision_repos.py --roster roster.csv --zuliprc provisioner.zuliprc --org <org> --no-rebind --invites-only
```

This does step 5 alone, and only for rows already provisioned (`repo_status` = `ok`). There is no
SSH, no repository creation and no deploy key. It invites new logins, replaces a changed login
(the old one's invitation and access go first) and an expired invitation, raises a collaborator
or an invitation with less than admin, and notices accepted ones. Every row with a login gets three or four GitHub reads per run, so a collaborator removed
by hand is invited again on the next run. It prints only the rows whose state changed or
failed, then one summary line, e.g. `invites: 1 invited, 2 accepted, 0 removed, 0 failed; 36
unchanged`, with `N raised to admin, ` after the invited when there are any. A run that changes nothing prints that line alone and leaves the roster file
untouched. Rows never provisioned are listed in that line (`… not provisioned yet (…): run
provision_repos.py without --invites-only`) and not touched. The exit code is 1 only when an
invitation failed. With `--dry-run`, a run that would change nothing (nothing to invite or
withdraw, no acceptance or other state to record, no failure) prints `nothing to change: no
invitation to send or withdraw, and no acceptance to record` under that line and exits 3, which
the admin bot answers with no plan (#708). It is safe in a loop, e.g. every 15 minutes:
`while sleep 900; do … --invites-only; done`.

**Your token stays on your laptop.** It goes only to api.github.com and, for the template push,
to github.com, through git's environment (never an argument, a URL or a file). It is never
printed or written to the roster, and it never reaches a VM: each VM holds only its own deploy
key.

**Token** (a fine-grained personal access token is best):

- Resource owner: **your workshops' GitHub organization**, `<org>`. Repository access: **All
  repositories**, so that the repositories the script creates are covered. The organization must
  allow fine-grained tokens (Settings → Personal access tokens), and may have to approve this one.
- Repository permissions:
  - **Administration: read and write**. It covers creating the repositories
    (`POST /orgs/{org}/repos`), the deploy keys (`GET`/`POST /repos/{owner}/{repo}/keys`) and
    the collaborators and their invitations (`PUT`/`DELETE
    /repos/{owner}/{repo}/collaborators/{username}`, `GET`/`PATCH`/`DELETE
    /repos/{owner}/{repo}/invitations`).
  - **Contents: read and write**, for the template push and the empty-repository check.
  - **Metadata: read**, which is always included; it covers the access check
    (`GET /repos/{owner}/{repo}/collaborators/{username}/permission`).
- No organization permission: participants are invited to their own repository only.
- With a classic token instead, the scope is **`repo`**.

(From GitHub's "Permissions required for fine-grained personal access tokens", checked on
2026-10-04, and for the collaborator endpoints on 2026-10-05.)

**In the organization's settings**, set Member privileges → Base permissions to **No
permission**: participants are invited to their own repository, never to the organization, and
a member would otherwise read every workshop repository.

## 2. `push_config.py`

```bash
# the release must be named: a wheel built with `uv build` from the release tag, or the tag
uv run python workshop/admin/push_config.py --roster roster.csv --refserve-url <refserve_url> --refserve-owner <github_org> --mention-after-s <mention_after_s> --wheel dist/zulip_agent_bridge-<version>-py3-none-any.whl --dry-run
uv run python workshop/admin/push_config.py --roster roster.csv --refserve-url <refserve_url> --refserve-owner <github_org> --mention-after-s <mention_after_s> --wheel dist/zulip_agent_bridge-<version>-py3-none-any.whl
uv run python workshop/admin/push_config.py --roster roster.csv --refserve-url <refserve_url> --refserve-owner <github_org> --mention-after-s <mention_after_s> --tag v<version>   # from the public repository
```

First, before any VM, it reads the release's `zab/config.py` and `zab/pins.py` from the wheel
or the tag. A wheel in the admin server's directory (`/var/lib/zab-admin/releases/wheels/`, the
bot's `--wheel`) is first checked against the SHA-256 that `deploy.sh` recorded as it placed it
(the last `wheel` line of `/opt/zab-admin/deploys.jsonl` naming it, #1364): other bytes are a
damaged copy, refused before any member is read, with the server's remedy, whatever the damage,
one that would read as a release without pins included. A wheel there that no line names, such as
one copied by hand, is refused unopened (`… can't be checked: …, doesn't name it`, #1462), as is
one whose line holds no SHA-256 (`… holds no SHA-256`); a file over 64 MiB is refused unread.
Each refusal ends with the one command that has `deploy.sh` place and record the wheel again
(BOOTSTRAP §11). Since 0.2.27 `deploy.sh`
records a wheel before it places it, so no run of it, cut or failed, leaves such a wheel; an
earlier release's run cut between its rename and its record, or whose record failed, could
(CHANGELOG.md, 0.2.27's upgrade notes). A record that is there but can't be read, and a
recorded wheel whose read fails, are refused too. A hand run's wheel from anywhere else, such as
`dist/`, has no record to compare, and is read as below and no more.
A wheel's are read as the admin bot reads them (#1258, #1273): each stored or deflated, at most
1 MiB by the size the wheel lists, checked before it is opened. Anything else
stops it with exit 2 and a `refusing:` line that names the remedy: another copy of the wheel,
or, for a file that long in the release itself, another release. So does a member that doesn't
read back, such as an encrypted one, a deflate stream that doesn't inflate (#1286), or one that
zipfile itself finds damaged (`BadZipFile`), whose CRC or local header doesn't match (#1299),
or whose local header claims a UTF-8 name that isn't (#1335), as the admin bot refuses the same
wheel. Until #1299 and #1335 push_config read those last two as unknown: for `zab/pins.py`, a
release without pins, whose rollout left the agent CLIs as they were. A wheel that doesn't open
at all (not a zip, or a damaged central directory) is refused the same way, as damaged, with
another copy as the remedy. Both files, a wheel's or a tag's (`git show`'s bytes), are parsed as
Python compiles them, as an import of the release would (#1364): a UTF-8 BOM and a coding
declaration count. What Python takes, a declared latin-1 file included, is taken; what it
refuses stops it as the release's own file, which another copy doesn't change, in the bot's
words: a syntax error, the compiler's own (a `return` outside a function), a null byte, bytes
the file's encoding doesn't decode, a BOM with another declared encoding, nesting too deep for
the parser (`the release's zab/config.py: doesn't parse:
…: give the fleet a release whose zab/config.py parses`, and the same for `zab/pins.py`). So
does a wheel that opens but lists no `zab/config.py`, or whose `zab/config.py` this user can't
read: `cannot read zab/config.py of the wheel <name>`, with another copy as the remedy, as the
bot says it. The bot refuses a `!rollout` of each of these when it is planned, but for a
`zab/pins.py` or a file it can't read, which its dry run, push_config's, refuses. A `--wheel`
with no file at that path is still `cannot read zab/config.py …`, with the tag's remedy.

Over SSH as `ubuntu` to each VM's address (§0), for each VM, in parallel (`--parallel 8`) and
independently:

0. **The owner check.** It reads the VM's own record of its owner (`/etc/zab-participant.json`
   and the hostname, both written at first boot, `workshop/ami/README.md`, "First boot"), and
   unless both name this participant, fails the row and copies nothing. A spare is accepted only
   for a row named in `--adopt-spare <slug>` (repeatable), which rewrites the record and the
   hostname for the new owner first, and gives `agent` the row's git name and e-mail.
   The same read gives the free space of `agent`'s home and the files the agent CLIs' links go to
   (#1934). A row with too little free space fails here, before any change, and before
   `--if-idle` looks whether the VM is in use: it needs 100 MB, or 1000 MB unless both links are
   seen to go to the release's pins, to files that are there (step 1). With a Codex seen at
   another version, `--if-idle` asks 100 MB alone, since it then skips the row. `ROOM_MB` in
   `push_config.py` has the measurements. A VM whose free space can't be read isn't refused for
   that.
1. It upgrades zab as `agent` (`uv tool install --force`, from the wheel or the tag). By itself,
   uv first removes the old release, and stops halfway if a `zab` that starts meanwhile writes its
   byte code there (#1934). So the old release's environment is first renamed to
   `~/.local/share/uv/zab-before`. After a failed install it is renamed back, and the install is
   tried once more, unless `ssh` itself failed or timed out: the first may then still run on the
   VM, under its lock, `~/.local/share/uv/zab-before.lock`. The row quotes uv's `error:` line with
   its causes, and says whether a `zab` runs on the VM and what to send. A bridge that runs
   during the install (without `--if-idle`) goes on; a part of zab that it first loads in these
   seconds isn't there, as before #1934. After a failure its files are back; after a success step
   4 restarts it.
   Once the release and its `config.toml` (step 3) are in, and before the services and the
   doctor (step 4), it brings the agents' CLIs to the pins of the release it installs (SPEC §8.3), its `src/zab/pins.py`, read from the wheel or the tag (a
   release before v0.2.22 has none, and the CLIs stay as they are). As `agent`,
   `agent_clis.py` downloads each CLI not at its pin (Codex when what `~/.local/bin/codex`
   links to isn't the pinned package's `bin/codex`, by its SHA-256; Claude Code when
   `~/.local/bin/claude` doesn't resolve to `versions/<pin>` with the pin's SHA-256; nothing
   run, #1413, but for Codex's `--version` where the release, one before v0.2.27, names
   no such hash; a `versions/` reached through a link fails the row, nothing changed),
   checks its SHA-256 and its `--version`, and only then switches: Codex's package into
   `~/.local/lib/codex-<version>` (build.sh's members, and every `bin/` program its
   `codex-package.json` lists, each an executable), Claude Code's binary into
   `~/.local/share/claude/versions/<version>`, as the native installer keeps it, each link in
   `~/.local/bin` replaced in one rename. The previous version stays; older ones are removed,
   but never one a process of agent's still executes (#1072), and none where the link named the
   pin's version already, on other bytes (#1413). A version's directory that is
   already there and that a running program uses, such as the Codex package a daemon still
   runs after a rollout cut off before its service install, stays and is linked again,
   where it holds the release's package as checked; where it doesn't, the row fails with
   nothing changed. Roll out the release the link names first: its service install
   rewrites the daemon's unit to that release's package and restarts the daemon off the
   directory, where `!restart codex` alone would start it from the same one again. That
   moves only zab's daemon, so also close any other Codex client running from the directory,
   such as an editor's app-server or a `codex` session started before the cut-off, which
   would fail the rollout again with nothing changed (#1232). Then send the rollout again
   (#1228). Where the link names that version already, or is npm's or a wrapper, which the rollout
   replaces, the row says `stop the Codex daemon first` instead (#1413), as the package's files were
   changed in place: on the VM, `sudo -u agent XDG_RUNTIME_DIR=/run/user/$(id -u agent) systemctl
   --user stop 'codex-app-server*.service'`, which ends the Codex turns running, and what they left
   running outside `zab job`: look at `!status` first. The row can wait, as the VM's Codex works as
   before. The rollout sent again replaces the package, and its service install starts the daemon.
   One run at a time changes them (`~/.local/state/zab/agent-clis.lock`), every run, at the pins
   too: a second, say of a rollout or a rollback sent while a run cut off by a deadline still goes
   on, waits two minutes, then fails the row with `agent CLIs: failed: another agent_clis.py run
   holds …; nothing changed`. The run that holds it stops downloading within 12 minutes of its start
   (`--deadline-s`, 720 s), and lets go of the lock about a minute later, where a
   CLI's `--version` check hangs to its own 60 s limit (#1228). So send that row's rollout
   again once 12 minutes have passed since the earlier one was cut off (its `⏱`, or a
   cancel), not at once: the resend's own two-minute wait for the lock covers that minute.
   If it fails the same way, send it once more before calling it stuck.
   Sign-ins, `~/.codex/config.toml` and Claude's managed settings are not touched by it. The row
   notes `agent CLIs: codex 0.157.1 → 0.169.1, claude 2.1.283 → 2.1.311`, and nothing when both
   are current; a failed download or checksum fails the row with `agent CLIs: failed: …;
   nothing changed`, and a note that the release and its config are in and the VM keeps its
   CLIs, which work as before; the rest goes on. The bridge's config resolves both links when
   it starts, so step 4 makes the switch take effect: its bridge restart runs Claude turns on
   the new Claude Code, and its `zab service install` rewrites the Codex daemon's unit, which
   names `…/codex-<version>/bin/codex`, and restarts a running daemon onto the new Codex. A Codex
   turn running then ends, and `--restart-codex`'s own restart, which would run the old package,
   is left out. Such a row notes `codex 0.169.1 installed: the daemon,
   on 0.157.1, restarts onto it at the service install, …`.
2. It installs the two zuliprc files into `/home/agent/.config/zab/` (0600, owner `agent`). A row
   with one that no client can use is refused before any file goes to its VM:
   `…/out/alice/codex.zuliprc: the key in [api] is blank, or holds a space`.
   `zulip_provision.py --hold --only <slug>` writes the file again.

   Then, still before the release, a run with one has the VM's Claude Code keep its sessions'
   transcripts (#1811), which it deletes 30 days after their last use by default: a topic that
   rested longer would go on without its conversation. As root, `trust_fix_remote.py
   --keep-transcripts`, sent over stdin, sets `cleanupPeriodDays` to 3650 in
   `/etc/claude-code/managed-settings.json`, every other key kept, and creates the file where there
   is none. The first time, the row notes `claude transcripts: kept 3650 days from now on
   (cleanupPeriodDays was unset)`; then nothing. A note that ends `(there was no
   managed-settings.json)` means that the image's file was removed on that VM: its other keys
   are still missing (§10, `claude store`). A transcript that is gone stays gone.
   `claude transcripts: FAILED: …` is a note too, never a failure of the row, and each later rollout
   tries again: what isn't a regular file, a link included, or isn't a JSON object, is left as it is
   (`… left as it is: …`; §10 says how to mend the second), and so is a file that a trust fix may be
   writing (`a trust fix is running on this VM`). **Not covered:** a participant whose Claude
   account belongs to an organization that sends managed settings of its own from claude.ai. By
   default Claude Code takes those alone and ignores the VM's file, but for a few keys, of which
   this isn't one (`managedSourcesBehavior`, `first-wins`: "How Claude Code combines managed
   sources", https://code.claude.com/docs/en/managed-settings, read Dec 24, 2026; not tried). By
   the same documentation, such a participant can set the key in `~/.claude/settings.json`, which
   holds unless the organization sets it too.
3. It writes `config.toml` from the workshop profile (SPEC §5.3): `machine = <slug>`,
   `default_project = ~/work/<repo>`, `default_workspace = "worktree"` (each topic works on its
   own branch in a worktree of the checkout), `max_concurrent_turns = 10` (per agent, SPEC
   §7.10), `mention_after_s` (`--mention-after-s`, §2.4), both bots allowed only for the
   participant (`allow_user_ids` set to the participant's id once `zulip_provision.py` or
   `roster_sync.py` has recorded it, and nothing else; until then `allow_emails` set to the
   roster e-mail, #1459), Codex `never` +
   `danger-full-access` at effort `high`, Claude `bypassPermissions` at effort `medium` (#1098;
   `--claude-effort`, §2.4), `bridge.unmentioned = "last"` (#1098; `--unmentioned`, §2.4), with
   the default
   models the release names in its `zab/pins.py`, 0.2.26's `gpt-6.3-astra` and
   `claude-fable-5-2` (#1074: new sessions take them, on the agent's own default where it can't
   use its model; existing ones keep theirs; a release naming none gets none), and `[render]
   refserve_url`, `--refserve-url`'s value, the central file server for turn snapshots (SPEC
   §10.7): a turn whose answer or diff links a file pushes its snapshot to the participant's
   repository as `refs/zab/turns/<session>/<turn>` (never a branch), and the links point to
   `<refserve_url>/<repo>/<sha>/<path>`, readable by anyone with the link. Its default is the
   MathAgents deployment's file server (the box at the top); `--refserve-url ''` leaves links
   off. Beside it, `refserve_owner`, `--refserve-owner`'s value (#693): the GitHub organization
   that file server serves, its `ZAB_FILES_ORG` ([`workshop/files/README.md`](../files/README.md)
   §3), which is the workshop's `github_org`. The bridge pushes a snapshot only for a checkout of
   a repository of it, so a workshop of another organization than the default, `MathAgents`,
   passes its own, or gets no file links. A VM keeps the value until a run with a release
   rewrites its `config.toml`; a config written before #693 has none, and its bridge takes
   `MathAgents`. `config.toml` goes in only once the release is installed (#996): zab refuses
   a key it doesn't know, so a failed install leaves the config that the VM's release starts
   on. The zuliprc files go in before the release, so that new keys reach the VM even then.
4. It installs the services and checks them, as `agent`, with the user runtime directory set
   (lingering makes it exist):

   ```bash
   sudo -u agent XDG_RUNTIME_DIR=/run/user/$(id -u agent) \
     DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$(id -u agent)/bus \
     bash -lc 'zab service install && zab doctor --service-env --json'
   ```

   `zab service install` restarts a unit whose text changed. One exception (#664, #997): a
   Codex daemon whose unit changed only in its open-file limit, `LimitNOFILE=`, or `OOMPolicy=`
   keeps running with its turns, and gets the limit at once with `prlimit`. If that
   fails, the row says so in a note, `codex-app-server.service: its open-file limit (65536)
   applies at its next start`: the daemon keeps its old limit until the VM boots or the
   participant sends `!restart codex`.

   The Codex daemon can still be starting when the first doctor runs: while a check reads
   "daemon unavailable", the doctor alone is retried every 3 s for up to 60 s before the VM is
   reported. What a failing check means for the row is §2.1.
5. Last, the agents' instructions, after the VM's list of its software, the `sage` wrapper and
   the apt source's repair (§2.2). This step runs after the release, the services and the doctor,
   so it never holds them up.
6. Then, after `--lean-shared` and before `--idle-stop`, or their defaults (§2.4), the page-cache
   warm-up (§2.3).

It collects the results into one table; the exit code is non-zero if any VM failed. Every
rollout holds idle stop off the VM while it runs (§8).

`--dry-run` connects to nothing. It prints one line per VM with each command by name, and the
files it would send (a bot key with the `out/` directory it comes from), then the table:
`dry-run alice (203.0.113.5): owner check; staging dir; idle-stop hold; scp config.toml
alice/codex.zuliprc …; keys; claude transcripts; zab installed; config installed; scp agent_clis.py;
agent CLIs; service install + doctor; …`, after a line with the release's pins, `agent CLIs: codex 0.180.0,
claude 2.1.358, …`: the dry run can't know each VM's versions, which its row gives once it runs.
That line
is what an admin bot's plan shows and hashes (docs/ADMIN.md §2.4, #361). `--dry-run --verbose`
prints every `ssh` and `scp` command whole instead.

### 2.1 Pending rows

Before the participants sign in, every doctor reports both accounts as signed out (`codex:login`,
and `claude account main`: "not signed in: send !login to this bot in a direct message"). A VM
whose **only** failing checks are these sign-in checks, matched by name, reads `ok (sign-in
pending)`: it counts neither towards "N VM(s) failed" nor the exit code. Any other failing check
makes the row `FAIL`.

**Before a participant joins Zulip** (#401), their row has no `zulip_user_id`, so the config
allows only their e-mail. The doctor resolves it as the bridge does (SPEC §5.2): the
`<bot>:allowlist` check passes when a Zulip user the bot can see has that address, which needs
the address to be visible to members. Otherwise both bots' allowlist checks fail ("no allowed
user yet: …"). On such an **unbound** row these are pending too: the row reads `ok (owner+sign-in
pending)`, or `ok (owner pending)`, with exit 0, and a line under the table counts these VMs:
the next `zulip_provision.py` records the participant's ID once they have joined, and the rollout
after it writes the ID in place of the e-mail, which decides until then (#1459). On a **bound**
row the rollout writes the ID, so the check passes; a failing allowlist check there stays a
`FAIL`, and so does the doctor's "nobody allowed: …" on
any row. The rule is in the admin checkout (`admin_common.allowlist_pending`), so it covers VMs
on older releases too.

**During a hand-over** (`--adopt-spare <slug>`, ORGANIZERS §7.2; #458), the row's checkout
`~/work/<repo>` doesn't exist yet: a spare's first boot makes only `~/work`, and
`provision_repos.py` clones the checkout after this run. With `--adopt-spare`, and only for the
rows it names, the doctor's check of exactly that path (`project:/home/agent/work/<repo>`) is
pending while nothing at all is there, not even a dangling link: the row reads `ok
(project+sign-in pending)` with exit 0. Anything else at the path, another `project:` check, or a
look at the path that fails stays a `FAIL`. The run without `--adopt-spare` that ends the
hand-over checks the doctor in full, so a checkout still missing then fails it.

### 2.2 The agents' instructions, the tools list and the `sage` wrapper

In step 5, in this order:

- **The `sage` wrapper** (#482): as `agent`, `sage_wrapper.py install` replaces the link
  `~agent/.local/bin/sage` of an image built before the wrapper with the newer images' wrapper
  (`workshop/ami/files/bin/sage`),
  which puts the Sage environment on `PATH` so that Sage's `giac(…)`, `r(…)` and `gap(…)` work.
  It acts only on what it recognises exactly, and notes `sage: …` for the row; its module
  docstring has the rules. A failure is `sage wrapper: …` in the failures column, and holds
  nothing up.
- **The VM's list of its software** (#475), `/etc/zab/tools.json`, which participants see with
  `!tools` (`workshop/ami/README.md`, "What the image holds"). As root, `tools_list.py install`
  gives an image built without one the list that the release carries, the first image's
  (`tools-nt-agents-2026-v3.json`), less each tool whose paths that VM lacks, marked as the
  rollout's own so that a later rollout may replace it. An image's own list is never
  replaced, and an image that writes one, every image since #474, never gets the first image's
  instead, even after its own is gone (it keeps `/usr/local/share/workshop/tools.toml`, the
  source it wrote it from): that list's versions are the first image's, Lean v4.34.1 among them
  (#1539). A failure is `tools list: …` in the failures column, and holds nothing up.
- **The apt source** (#947): an image built with Macaulay2's PPA pinned to a Launchpad snapshot,
  the Oct 19 image's among them, leaves `/etc/apt/sources.list.d/macaulay2.sources` naming
  `snapshot.ppa.launchpadcontent.net`, which Launchpad has since expired, so every
  `apt-get update` on the VM fails. As root, `apt_repair.py` reads that file as apt does
  (deb822: comments, other fields and stanzas with `Enabled: no` don't count), and acts only when
  it is a regular file whose sources are such a snapshot and nothing else: it holds the installed
  macaulay2, macaulay2-common, gfan, msolve and libmsolve3 (`apt-mark hold`), so that a source
  added later can't change them unasked, then removes the file. While another program holds
  dpkg's lock, as Ubuntu's daily package job may soon after a start, it tries again every 2 s for
  up to 2 minutes, and says so when it waited more than 5 s (`…; waited 40 s for dpkg's lock`,
  #1779). A lock held for longer, another failure of the holds, or a `dpkg-query` that can't read
  dpkg's database keeps the file, so the next rollout tries both again; until then
  `apt-get update` on that VM fails as before. The lock alone doesn't fail the row, since nothing
  else in a rollout needs the repair: a note has dpkg's own words, `apt: hold failed, so … is kept
  for the next rollout: waited 119 s: dpkg frontend lock was locked by another process with pid
  1234 (apt-get)`, say, and an `!adopt-spare` goes on to its second `push_config.py`, which
  tries again. It does nothing where the file
  is gone or apt reads no snapshot in it (the PPA itself, say), so a rerun changes nothing. It
  leaves alone a file naming the snapshot beside other sources, a link or another kind of file,
  but says so (`apt: kept …`), since apt may still fail there: look at the file and fix it by
  hand. The row notes `apt: removed …; held …` and `apt: kept …`; any other failure is
  `apt source: …` in the failures column, and holds nothing up. Newer images carry no such source
  (`workshop/ami/build.sh` removes it at the end of the build). `trust_fix.py` runs the same
  script first where its `--apply` will run `apt-get update` (§10).
- **The instructions:** `~/.codex/AGENTS.md` gets a managed block, between
  `<!-- zab:managed:start -->` and `<!-- zab:managed:end -->`, from
  `workshop/ami/files/agent-instructions.md`, whose line `<!-- zab:tools -->` becomes the tools
  section, made from that list, so that the instructions never name a tool the VM lacks. The
  text itself names no Lean or Mathlib version, since every VM gets it whatever its image: it
  sends the agents to the Lean entry of that section and to `lean --version` (#1539). Below
  the block is the participant's own section, *About me and standing instructions*, where the
  agents note facts about the participant and standing instructions for every topic (#1113: a
  topic's notes stay in the topic). A rerun replaces only the block, and the section's intro
  if it is still, byte for byte, one zab wrote before; an intro the participant edited stays.
  `~/.claude/CLAUDE.md` becomes `@~/.codex/AGENTS.md`, so both agents read one file. The splice
  runs on the VM as `agent` (`agent_instructions.py`, uploaded with the text); a file with broken
  markers, or that is not UTF-8, is left alone and reported (`agent instructions: …`). Every
  string of the list is made inert before it reaches the block: no `@` that Claude Code's import
  scanner could take for an import (DECISIONS' verification log, 2026-10-18), and no HTML comment
  or format character; `tools_list.py` and `agent_instructions.py` say how.

### 2.3 The page-cache warm-up

Every release rollout installs `/usr/local/lib/zab/warm_cache.py` and the root unit
`zab-warm-cache.service` (#461, #483), enabled for every later boot, a start by the waker
included, and not started by the rollout, which runs its dry run instead: a row fails if the
script can't run there. After each boot it waits for the bridge, then reads into the page cache
the agents' CLIs, then the shared Mathlib and its toolchain, then Oscar's files on a VM whose
participant used Oscar in the last 7 days (#475). Its reads are capped (80 MB/s and 1500 IOPS,
under gp3's baseline, which the bridge and the agents share), it reads at most half the
available memory, and its own reads leave access times alone. On the test VM, an `import
Mathlib` started right after a wake took 85 s with it (110 s without), and about 10 s once it was
done, about 3 minutes after boot. `journalctl -u zab-warm-cache` has its line for each boot,
`zab-warm-cache: read …`. `warm_cache.py`'s module docstring has the order, the rule for Oscar
and its limits; `--uninstall` removes it.

### 2.4 Other options

- `--claude-steer` (the default from #310) writes `[backends.claude] steer = true`: a message sent
  during a Claude turn goes into it (↪️), as with Codex. `--no-claude-steer` writes `steer =
  false`, and such messages wait for the turn to end (⏳). One line says which: `claude steer: ON`
  or `OFF`.
- `--multi-party` (the default) writes `bridge.multi_party` where the release has it (#35), and
  prints `multi_party: on`, `OFF` or `absent from this release`. **`--no-multi-party` is the
  fleet-wide kill switch** for a multi-party bug: it rewrites every VM's config and restarts
  every bridge, which interrupts running turns, so run it at a break, or with `--only` for the
  affected rows first. With it off, an agent mentioned in a topic also answers its owner's later
  messages there without a mention, and a message that starts with a mention of someone else's
  bot no longer reaches the sender's own. It also limits #713's rule: with it on, a message
  without a mention goes to both agents in a channel where the participant is the only person,
  starting the session of one without a session in the topic (SPEC §4.5); with it off, such a
  message goes only to the agents with a session in its topic, in any channel, and starts none,
  so new topics need a mention (ORGANIZERS §4.1).
- `--unmentioned last|all` (#1098) writes `bridge.unmentioned`, who gets a message without a
  mention (SPEC §4.5, "The rule `last`", #878), where the release has it (0.2.19 and later);
  without it, `last`: such a message goes to the agent that the topic's last mention named, or to
  both in a topic where none has been named yet. `all` sends it to both agents. A participant's
  DM `!unmentioned all` or `!unmentioned last` sets their VM's own rule, which beats this
  default whatever a rollout writes. Named for a release without the key, the run is refused;
  otherwise such a release gets no key. One line says the value: `unmentioned: last (…)`.
- `--claude-effort LEVEL` (#1098), one of `low`, `medium`, `high`, `xhigh` and `max`, default
  `medium`, writes the effort new Claude sessions start at (Codex's stays `high`). A session
  keeps the effort it was created with, and `!effort` changes it. One line gives both:
  `default efforts: codex high, claude medium (…)`.
- `--mention-after-s SECONDS` (#711), 0 to 86400, default 120, writes `[bridge] mention_after_s`
  (SPEC §4.8): a turn that ends after running SECONDS or more mentions its owner, as a failed
  turn does, so the topic shows **@** in Zulip's left sidebar; at 0, every turn
  that completes or fails does. A turn that a bridge restart ended never does, and a failed
  sign-in's `!login` line does only after an answer, whatever the value (#1329; ADMIN §2.1). Pass the workshop's, `admin.toml`'s `mention_after_s`, as the
  admin bot does: a run without it writes 120. One line says the value: `mention after: 120 s
  (…)`. It needs a release, since only a release rollout writes `config.toml`.
- `--claude-raw-log meta` records each later Claude turn's raw stream, line types, block kinds and
  lengths, no content, in `/home/agent/.local/state/zab/raw/<turn>.jsonl`, for a lost answer
  ("(no final message)"); `content` also records the text of every stdout line that is a JSON
  object and no error: the participant's work (the agent's texts, its tool inputs and outputs),
  so only with their consent. Since #1439 it keeps only the shape, as `meta` does, of stderr's
  lines, of a line that isn't JSON, of an API-error message and of a failed result, whose text
  can hold what a sign-in gives. It restarts that bridge; a rerun without the flag turns it off. One
  line says the mode: `claude raw log: off (…)`, or `meta` or `content`.
- `--row-setting SLUG:KEY=VALUE` (#1147; repeatable) gives one selected row its own value of one
  of the five settings above, in place of its flag's: KEY is `steer`, `multi-party`, `raw-log`,
  `unmentioned` or `claude-effort`, VALUE as the admin bot's `!rollout` takes it (`on`/`off`,
  `off`/`meta`, `all`/`last`, an effort level). Each such row has a line of its own after the
  lines above, `row <slug>: <key>=<value>, … (its own; every other setting as the lines
  above)`: for its other settings, the flags' lines hold for it too.
  A release without a key reads it as the flag: multi-party and steering off are left out, and
  the line says `<key>: absent from this release`; steering on or `unmentioned` is refused. The
  flags and these words are all a run writes: a rerun without them writes the defaults. The
  admin bot keeps each row's settings across rollouts (#1147; ADMIN §3, action 4): it passes a
  named value that every row has as the flag, and each row's other named values as this.
- `--restart-codex` stops the old bridge first, then restarts the Codex daemon unless a Codex turn
  is running (the row's note says so; rerun it later), then starts the new bridge. Codex threads
  loaded before an upgrade keep their old environment until the daemon restarts, and the bridge
  refuses to reopen them until then: a release that changes that environment needs it, as the
  per-bot commit identity did (#214). It needs a release.
- `--if-idle MINUTES` (#996; the bot's `!rollout … if-idle` passes 10) rolls out only an idle VM
  (`idle_stop.not_idle`): no turn, background job or SSH login open (its own session and the
  status reads aside), no message taken in and no turn started or ended within MINUTES, a
  5-minute load under 0.5, and no other rollout's or final sync's hold (§8). `idle_stop.py
  --in-use` reads it after the owner check, sent on stdin as `--start-stopped`'s. Then, under
  the rollout's hold, it
  closes the VM's admission gate (`zab gate close`, SPEC §7.4.1), once its bridge reads `active`
  (a bridge still starting is skipped: `not idle (its bridge is activating, not active)`). The
  bridge then starts no new turn, and the gate's answer, read under its lock, holds every turn
  admitted before it. Only if that still shows none, and no activity within MINUTES, does the
  run stop the bridge, upload and install. Its service step starts the bridge it stopped once,
  with no restart after (`SERVICE_INSTALL_IDLE_CMD`), and the new bridge keeps a gate that isn't
  stale through its start (past a 5-minute install it opens a stale one, and queued messages
  run from then). The run opens the gate (`zab gate open`) then, and starts the bridge again
  however the row ends; a message sent meanwhile is held, then answered. A participant's
  `!login` sign-in under way is in the gate's answer (`sign_in`), and skips the row: `not idle
  once the gate closed (a !login sign-in under way)`; an answer without it, from a build of the
  gate before it, can't say, and skips the row as `sign-ins unknown` (#1223). A `!login` sent
  while the gate is closed waits for it to open, and is told to be sent again if the bridge
  stops first (#1196). A side question (`!btw`) isn't checked: the stop cuts it, and it is
  asked again.
  - **Skips.** Another VM is skipped, unchanged: `skipped` under `install`, and `skipped: not
    idle (…)`, or `not idle once the gate closed (…)`, under `failures`, counted under the
    table. A release before 0.2.27 has no `zab gate`: `skipped: no admission gate (zab <
    0.2.27): use !rollout without if-idle`, never the check and stop without it, and so is a
    VM whose zab has it while its running bridge is older (a rollout that installed the
    release, not its config): `skipped: its running bridge has no admission gate (an older
    release still runs): use !rollout without if-idle`. A skip isn't a failure: with no row
    failed, the run exits 0.
  - **A gate never stays closed.** Each row's `finally` opens the gate and starts the bridge,
    and checks that start. A run that dies (SIGTERM at the admin bot's deadline, then SIGKILL
    30 s later) catches SIGTERM: its rows under way fail fast, their `finally` starting the
    bridge without waiting for its READY (`--no-block`), each step sent once more if the
    signal cut its own `ssh`, and a row not begun starts no stopped VM. A run killed outright
    between its stop and its start (SIGKILL, a restart of the admin bots) leaves the timer it
    armed before the stop, `zab-rollout-heal`, which starts the bridge an hour later; the run
    removes it once it has started the bridge, and a removal that fails is a note on the row,
    `restart timer NOT removed: zab-rollout-heal.timer may start the bridge within the hour,
    after a stop made meanwhile` (#1203). A gate left all the same is opened by the
    bridge once it is older than 5 minutes, at its start or while it runs. A rollback to a
    release before 0.2.27, which has no `zab gate`, closes none: `--if-idle` refuses such a
    release before any VM (below).
  - A row whose idle-stop hold, or whose restart timer, can't be set fails before its bridge
    stops: idle stop could power the VM off under the run, and a run killed after the stop
    would leave the bridge down.
  - **No Codex daemon is restarted** (#1350). A Codex sub-agent can run there with no turn of
    zab's, which no check reads (SPEC §8.4), and a restart would end it. So `--if-idle` refuses
    `--restart-codex`, and `--codex-binary` with another path than the default, whose Codex its
    check doesn't read (#1203). Its service step is the release's own `zab service install
    --keep-codex`: where that install would restart a Codex daemon (its unit changed in more
    than the lines a reload takes) or stop one (a managed `codex-app-server*.service` it no
    longer writes), it leaves every daemon's unit as it was, unwritten, unremoved and not
    restarted, installs the rest and says so. That decision is the install's, made on the VM
    after every earlier step of the row, from the lists it then acts on, whatever the login
    shell's PATH, its profile or a link did meanwhile. Such a row is installed but for its
    daemon: `ok` under `install`, the bridge on the new release and its Codex daemon on its old
    unit, `note: codex daemon kept: the bridge is on the new release, but its Codex daemon runs
    on under its old unit, which this install would have restarted or stopped: roll this row out
    without if-idle at a break, which applies the Codex units' changes`; a line under the table
    counts those rows apart from the skipped ones, `1 VM(s) updated but for the Codex daemon,
    which runs on under its old unit: roll them out without if-idle at a break, which applies
    the Codex units' changes`. A service step that fails after keeping it, or whose `ssh` is cut
    before its doctor answers, fails the row, as any, isn't counted there, and has `note: codex
    daemon kept: the service install left its Codex daemon's unit as it was, …, and the service
    step then failed or was cut off: …`. A managed `codex-app-server*.service` the release no
    longer writes, beside the daemon's own, is seen by the install alone, not by the checks
    before the gate: with one there, every `--if-idle` rollout keeps the units and restarts the
    bridge, until a rollout without it removes that unit. A daemon is taken as stopped only where
    `systemctl is-active` says `inactive` or `failed` (#1435).
  - **A release no VM can take so is refused whole** (#1435): exit 2, its dry run too, so that
    the bot offers no plan, with no VM reached, none started by `--start-stopped`, and no line of
    `--auto-result`. That is a release whose service install has no `--keep-codex`, `refusing:
    this release's service install can't keep the Codex daemon (it has no --keep-codex: a
    release before 0.2.27, or an early candidate of it): use !rollout without if-idle`; and one
    that renders the daemon's unit otherwise than this push_config predicts (`RENDERING`, below),
    `refusing: this release renders its Codex daemon's unit as rendering …, this push_config
    predicts …, so it can't tell which VMs' daemons the service install would restart: use
    !rollout without if-idle`.
  - **The checks before the gate are a pre-filter.** They skip a row untouched where the
    daemon's change can be known before anything is installed, so that it isn't left updated but
    for its daemon. A row whose Codex the release's pins would move (its daemon restarts at the
    service install) is skipped before its gate: `skipped: Codex 0.168.0, and this release's
    0.169.1 would restart its daemon: use !rollout without if-idle`. So is one whose daemon's
    unit the service install would rewrite (#996; one read, `daemon_read_cmd`): its `ExecStart`
    names another package than the link (an earlier rollout moved the link, then failed before
    its service step), `skipped: its Codex daemon runs Codex 0.157.1, its link Codex 0.169.1:
    …`; or the config this run installs changes what the unit takes from it, as the VM's install
    would render it: its socket, its PATH whole (the config's directories, then those where
    agent's login shell finds codex, claude, uv, git and gp outside the four PATH always ends
    with), `service_env` such as `--claude-raw-log`'s `ZAB_CLAUDE_RAW_LOG`, in order, and
    `CODEX_HOME` (the config's, else the login shell's, else `~/.codex`), each of the config's
    paths resolved on the VM as zab's loader resolves it: `skipped: its Codex daemon's unit
    would change (ZAB_CLAUDE_RAW_LOG): …`, or the same values spelled otherwise than zab writes
    them (`the spelling of its values`); or the unit isn't what the release's code writes,
    by its `zab/pins.py`'s `CODEX_DAEMON_REVISION` (`unit_revision`: the unit without the
    values a config gives it and the lines a reload takes), as for a release that changes it,
    or a unit edited by hand: `skipped: its Codex daemon's unit is of revision …, this
    release's …: …`. The prediction is push_config's own: a release whose renderer gives the
    fixed config's unit otherwise than push_config's `RENDERING` (`CODEX_DAEMON_RENDERING`,
    PATH included) is refused, until the admin server runs that release's (above). Everything
    is read as agent, who installs the units, the login shell's answers in the environment the
    install starts it in (`_SERVICE_ENV`), the programs looked up as it looks them up
    (`shutil.which`), the unit where it writes it (`$XDG_CONFIG_HOME`). Zab never reads an
    agent's credential file, and the unit's path is the VM user's to plant, so the VM's own
    Python reads the unit (`UNIT_READ`): opened with `O_NOFOLLOW` (a link there opens nothing)
    and `O_NONBLOCK` (a FIFO can't hang it), and sent only if it is a regular file with one
    link, of at most 64 KiB, that begins with zab's `# Managed by zab service install`; else
    nothing, which skips the row as unread. A parent directory that is a link is followed, as
    the install follows it; the marker is what holds there: no credential file begins with it.
    The read's other parts send paths (the link's target, the lookups, the config's paths
    resolved), three named environment values and `zab --version`'s version, never a file's
    contents. With a release's pins, a row whose login shell finds codex or claude outside
    the standard directories, after `~/.local/bin` on its PATH, is skipped too where that
    would change the PATH: the release links them there before the install, which would then
    find them there. So is a row whose login shell sets `ZAB_CONFIG` to another file than
    `~/.config/zab/config.toml`, or to a path with `..`: the install, run without `--config`,
    would read that one. A row whose link, unit, paths or login shell's answers can't be read
    is skipped too, the skip naming which (`its login shell's answers unread …`), as is one
    whose answer repeats a section's marker, which only a section's own text can do. A row
    skipped for its daemon goes out without `--if-idle`. What these checks see is what the VM's
    own login shell shows them, before the release and the agent CLIs' step; whether the
    daemon restarts is the install's own decision, above.
  - `--auto-result` (#996, #1938) prints one line per row, for the admin bot, whose every
    `!rollout` passes it, with `--if-idle` or without: `auto result: ` and JSON, from which the
    bot writes what the result begins with (ADMIN §2.4 step 5). Each comes as its row ends, once
    its VM is stopped again, so that a kill of the script leaves those of the rows it was done
    with. It needs a release, and prints none in a dry run. The line has the row's `needs`, what it needs from a person, each with
    `why`, the bot's command to `send` (`{}` for the row) and `when`; none for a row with nothing
    to do (`push_config.needs`, where that alone is decided); `pending`, whether it waits for its
    participant's sign-in or for them to join Zulip; its `outcome` (`updated`; `skipped`, in use or
    `unread`; `refused`, which trying again won't change: no gate, a bridge without it, sign-ins
    unknown, `codex-restart`, `codex-kept` (installed but for its Codex daemon's unit,
    `installed` true), or `roster`; `failed`) with its `kind` (for a failure, its step:
    `before-release`, `release`, `config`, `agent-clis`, `service`, `doctor`, `reopen`) and
    `reason`; `installed`; `active`, the bridge's state at the end of a run that stopped it;
    the doctor's failing checks; `before`, the zab read before the gate; and `later`, the later
    steps' failures, which `outcome` doesn't count. Every text is cut and redacted. The outcomes
    were made for an automatic update of idle VMs by the admin server, which isn't built (decided
    Dec 23: not now).
    - **A row refused before any connection** (#917, §4's "One VM, one row"; it is a failure
      in the run's table and exit code, as before) is, in its line, `skipped` with kind
      `unread` when its VM can't be told now: EC2's read failed, or its region's, or the VM is
      stopped, pending, or running with no address (try again later; so an EC2 outage never
      reads as a failed install on every row); and `refused` with kind `roster` when the
      roster names it wrongly: another row names its VM too, or it is in another region, not
      a live VM of the scope, or another participant's (the roster's to fix). Any other
      refusal of its address stays `failed`, `before-release`.
    - **A run refused before any row** (a roster with an `instance` but no `--region` or
      `--scope-tag`, no boto3, or the roster not reading again) exits 2 with no `auto result:`
      line at all: the bot's summary lists each row it named as `not reached`, with the exit.
  - `--if-idle` needs a release, and neither `--adopt-spare` nor `--lean-reclaim apply`, whose own
    check and stop of the bridge would come after the gate is open again.
- `--lean-shared` (#205) makes `~/lean/workspace`'s Mathlib the VM's one shared, read-only copy
  that Lean projects link to; harmless where it is shared already. `--lean-reclaim report|apply`
  lists, or replaces with the shared link, the private Mathlib copies in the participant's
  checkouts and worktrees (only while no turn runs).
- `--idle-stop MINUTES` (§8).
- **The defaults** of the admin bot's `!rollout`, which passes them when the command leaves out
  `lean-shared` or `idle-stop=` (ORGANIZERS §3.5). Both need a release, and each excludes its
  explicit flag. `--has-waker` goes with `--idle-stop-default`.
  - `--lean-shared-default` runs `--lean-shared`'s step, its check and rollback included, on a
    VM whose Mathlib isn't shared yet: `~/lean/workspace/.lake/packages` is a directory, or
    `lean-project` is missing. On a VM that has both, only a probe runs, with the instructions
    step, and no timing build. A VM with no Lean workspace is noted, not failed.
  - `--idle-stop-default MINUTES` (at least 10) runs `--idle-stop MINUTES`'s step, last, on each
    VM whose waker is on and whose idle-stop timer isn't on, unless its idle stop was turned off
    on purpose (§8). Every VM is probed first. A timer that is on keeps its minutes, and gets
    this release's `idle_stop.py`, so that its rules are the release's (#655: a running
    background job holds the VM up). Where the waker is on, a timer installed but not enabled is
    turned on again. Every other VM is left as it
    is, with a note, which is a warning where the timer is on and the waker isn't.
  - `--has-waker SLUG[=INSTANCE]` (repeatable) names a row whose waker is on; `all` names every
    selected row. With `=INSTANCE`, as the admin bot passes it, the VM must also be that EC2
    instance, the one the waker's config names for the row. The VM's own ID is read from
    cloud-init's `/var/lib/cloud/data/instance-id`. A VM replaced by hand since its `!waker on`
    is one the waker can't start, so it gets no idle stop. A slug that isn't in the roster is
    an error, and so is a slug given twice.

  A hand rollout equal to the bot's `!rollout v<version> all`, once every row's waker is on (§8:
  the waker first):

  ```bash
  uv run python workshop/admin/push_config.py --roster roster.csv --refserve-url <refserve_url> --refserve-owner <github_org> --mention-after-s <mention_after_s> --wheel dist/zulip_agent_bridge-<version>-py3-none-any.whl --lean-shared-default --idle-stop-default 60 --has-waker all
  ```

  Otherwise name the rows whose waker is on: `--has-waker alice --has-waker bob`. The dry run
  shows each VM as a new one, with every step the defaults may take.
- `--start-stopped N --region R --scope-tag KEY=VALUE…` (#995; the bot's `!rollout` passes it,
  `--scope-tag` once per scope tag, as the `aws/` scripts' `--tag`): a row whose VM EC2 shows
  stopped is started for its row, waited for until it lets an SSH login in, rolled out, then
  stopped again at once, unless it was used since its start, as `idle_stop.py --in-use` reads
  it on the VM: a turn or a message taken in since then (zab's activity), or a turn, a
  background job or a login still open when it reads. A VM it can't read is left running too,
  and after 3 of them in a row the run starts no more, and exits 3, or 4 if a row wasn't done
  either; `--halted-in WORKSHOP`, which the admin bot gives the later workshops' runs of a plan
  of every workshop after such an exit (#1031), starts none from the first row. A VM left running
  stays up for its idle stop where that is on, and otherwise until someone stops it. At most N VMs
  that the run started are being started, rolled out or checked at once; one left running gives its
  slot back. A VM running, or started meanwhile by the waker, is left running; one stopping is
  waited for, 5 minutes at most. A start that fails fails its row alone, and is never taken for
  this run's: a VM EC2 then shows up (someone else's start, or this one's whose answer was lost)
  is left running, its cell `start failed (…), VM up: left running`; one still stopped reads
  `not started: …`, with `a start may still reach it: look at it` unless EC2 answered the error:
  a server error (HTTP 5xx, such as `InternalError`) is no such answer, unless it says that the
  VM had no capacity (`Insufficient…Capacity`) or the request was throttled
  (`RequestLimitExceeded`, `EC2ThrottledException`; #1031).
  A VM that lets no login in within 5 minutes of its start is stopped again; one whose new
  address another row keeps is too, at once, its row naming that row (#1410). Just
  before a stop the run reads EC2's `LaunchTime` again, which each start of a stopped VM changes,
  and leaves the VM running when it isn't its start's (someone else, the waker say, stopped and
  started the VM since) or can't be read, which counts towards the 3 above; the row says which, and
  `!stop <slug>` for when nobody uses it (#1410). A row recorded for another region than the run's is refused with
  no start. A line says each start and stop as it happens; the table gets a `power` column, and a line under it counts the VMs
  started. Its dry run reads no EC2 and prints one fixed line. It needs boto3 and the role's (or a
  profile's) EC2 permissions, as `power.py`. **A run killed** (the admin bot's deadline, say)
  leaves the VMs it started and hadn't stopped yet running, under the rollout's one-hour
  idle-stop hold: read `status.py` (`!status all`), and stop those that shouldn't run.
- `--uninstall` (§6).

## 3. `status.py`

```bash
AWS_PROFILE=<profile> uv run --with boto3 python workshop/admin/status.py --roster roster.csv \
    --tag workshop=<ws> --tag zab-scope=<SCOPE> --csv status-$(date +%H%M).csv
```

Gathers `preflight.json`, `zab doctor --service-env --json`, as `push_config.py` runs it, and `zab
status --json` from every VM, and prints a table: participant, host, Codex login, Claude login,
git push, math tools, bridge, sentinel (#588: `ok`, or a state such as `down` in which DM
`!restart` won't work), active sessions, load, memory, disk, last error, then one line such as
`signed in: 12 both, 3 Codex only, 2 Claude only, 19 neither; 0 unreachable, 0 stopped, 0 doctor
FAIL`. Unreachable hosts are rows. Run it every 30 minutes during the workshop.

- **The logins** come from the live doctor, so that a stale `preflight.json` can't hide a
  sign-out: `ok` when signed in, `no` when only the sign-in checks fail, `FAIL` for any other
  failure (a Codex daemon down, `claude auth|config <name>`). Git push comes from a preflight push
  test, else the roster's `repo_status`; the math tools from the doctor's `service:python` and
  `service:gp`.
- **The bridge** reads `active, sign-in pending` when the only failing doctor checks are the
  sign-ins (as `push_config.py`'s `ok (sign-in pending)`), and an unbound row's allowlist checks
  add `owner`: `active, owner+sign-in pending` (#401; §2.1). A bound row whose VM still allows the
  e-mail only passes while the bots can see the address, and otherwise shows `active, doctor
  FAIL` until a rollout of that row writes the ID; any other failing check shows `active, doctor
  FAIL` and the check under *last error*.
- **Strain.** Load (the 1-minute average over the CPU count), memory in use and the root file
  system's use are each marked `!` when the VM is under strain (load at least the CPU count, under
  10% of memory available, disk 90% full; a full disk also names its free space, in binary GB as
  `df -h` counts them: `92% ! (15 GB free)`), and a line before the summary names those VMs, for
  example `under strain: bob (mem)`: look there first when a participant reports a slow or silent
  agent.
- **Stopped VMs** (idle stop, §8): EC2 is read first, by the scope tags, once per region in the
  roster's `region` column (us-west-2 when empty, for a row launched before `launch.py` recorded
  it), those of every row, with `--only` too, so that a row reads the same either way (#1408). The
  match is the instance the row's `instance` names, or for a row without one (#917) the
  instance at the row's `ip`,
  never the `participant` tag, which after a hand-over still names the old VM. A VM that EC2 says
  is stopped, stopping or starting is not tried over SSH (#439): its bridge reads `stopped`,
  `stopping` or `starting`. A running VM that SSH can't reach is looked up again, and otherwise
  stays `unreachable`: a real problem. The lookup needs boto3 and a credential with
  `ec2:DescribeInstances` (`AWS_PROFILE=<your profile> uv run --with boto3 python
  workshop/admin/status.py …`). Without them, or with `--no-ec2`, the VMs are tried over SSH only
  where no row has an `instance`; otherwise every row reads `unreachable` (§4).

`--json` prints the same rows as JSON for the admin server (docs/ADMIN.md §4.1), plus per VM the
zab version, idle stop (timer enabled and active, its minutes, the last verdict in
`/var/log/zab-idle-stop.log`) and the last activity, and from zab 0.2.27 on the five rollout
settings its bridge reports (`settings`, #1163: `running`, the defaults `zab run` recorded once
ready, and when, `ready_at`; `chosen`, the participant's own `!unmentioned` over the default;
`file`, the config's now; a value not of `!rollout`'s shape is null), and the tokens recorded for
the turns that ended in the hour before the read (`tokens_last_hour`,
#1108). The table is unchanged. `--tag KEY=VALUE` (repeatable) scopes the EC2 lookup, as in
`workshop/aws/`.
`--read-user-only` (#998) reads as `zab-monitor` alone, never as `ubuntu`, so that no read is a
login idle stop counts, and leaves out a VM that user can't read: the admin server's collector
sweeps the VMs whose idle stop may be on so (docs/ADMIN.md §4.1).

## 4. The roster: `roster.csv`

```
slug,github,first_name,last_name,email,repo,host,ip,instance,region,host_keys,zulip_user_id,zulip_invite,zulip_channel_id,notes
```

Those are the columns every roster has. The scripts add five more, `repo_status`,
`github_invite`, `name`, `excluded` and `keep_until`, and keep any column they don't know. The organizers
supply the input columns (ORGANIZERS §3.1), or `roster_sync.py` makes the rows from the
workshop's participants' channel (§4a): one per subscriber, linked by `zulip_user_id` from the
start, with their Zulip name in `name`.

- `slug`: the participant's identity, from which everything is named: the VM `ws-<slug>` and its
  `participant` tag, the bots `Claude · <slug>` and `Codex · <slug>`, the channel
  `#<slug>-sandbox`, the repository `<org>/<slug>` and `~/work/<slug>`. Lower-case letters,
  digits and inner hyphens, 1 to 32 characters. **Reserved**, since the admin commands read
  them as keywords or settings (`RESERVED_SLUGS` in `roster_import.py`, which `roster_sync.py`
  shares): `all`, `spares`, `every-workshop`, `hold`, `protect`, `lean-shared`, `restart-codex`, `if-idle`,
  `invites-only`, `no-invite`, `unsynced`, `export`, `steer`, `idle-stop`, `multi-party`, `raw-log`,
  `unmentioned` and `claude-effort`; and
  `zab-spare-N`, the spares' names.
- the names, `first_name` and `last_name`, and `email` (required): the address the organizers
  invite to Zulip (ORGANIZERS §1.5), which the bots allow (`allow_emails`) until the row has a
  `zulip_user_id`, and git's `user.email` on the VM. A row of `roster_sync.py` has the address
  the provisioner sees, or Zulip's placeholder for one hidden from it, and its `zulip_user_id`
  binds it either way.
- `repo` (optional): another checkout name under `~/work/` instead of the slug, or `owner/name`.
- `region` (optional): assigns a row to a region before its first launch
  ([`workshop/aws/README.md`](../aws/README.md), "Regions").
- `github` (optional): a manual override for a participant whose Zulip GitHub field stays empty
  (§1b); otherwise `provision_repos.py` writes it.
- `notes` (optional): free text for the organizers; no script acts on it.
- `keep_until` (optional): a kept VM's end (docs/ADMIN.md §11.5), in the form `!keep-until`
  takes: `2026-11-30` (at 15:00 UTC) or `2026-11-30T15:00` (UTC). An empty cell keeps the
  recorded value.

Slugs and e-mails must be unique, compared case-insensitively. The scripts fill in the rest:

| Column | Filled in by |
|---|---|
| `host`, `ip`, `region`, `host_keys` | `launch.py`, or `adopt_spare.py` for a spare handed over (`host_keys` holds the console's host-key fingerprints, which `scan_hosts.py` checks) |
| `instance` | the VM's instance ID (#917), by which every script finds it; a row with one keeps in `ip` only the address its VM had. A row without one, launched before, is found at its `ip`, its Elastic IP |
| `zulip_user_id`, `zulip_invite`, `zulip_channel_id` (the sandbox) | `zulip_provision.py` |
| `repo`, `repo_status`, `github`, `github_invite` | `provision_repos.py` |
| `name`, `excluded` | `roster_sync.py` (`excluded` = `yes` for a row `!roster remove` took out) |
| `keep_until` | `keep_until.py` (`!keep-until`) |

**One VM, one row (#917).** Each row names its VM one way: by its `instance`, or, for a VM launched
before #917 that `scan_hosts.py --rekey` hasn't named yet, by its `ip`, its Elastic IP. No two rows
may share an `instance`, and no two may share an `ip` unless both have an `instance`, whose `ip` is
then only an address their VMs once had: every script that reads the roster before it acts refuses
such a roster whole (`duplicate instance …`, `duplicate ip …`). Only `launch.py` takes two rows at
one `ip`, and clears the stale one (#1406). `workshop/aws/README.md` says which runs of
`teardown.py` and `protect.py --off` don't read it. Nor may two rows reach one VM, one by
its instance and the other at an address EC2 shows on that VM now, which the roster's cells can't
show. So whenever the roster names any VM by its instance, every script that connects to the VMs (the
rollout, `!status`, the trust fix, the final sync, the exports, the repositories, `scan_hosts.py`,
`join_server.py`) first reads the workshop's VMs from EC2, with `--region` and `--scope-tag`, which
the bot passes (by hand: add them, with boto3). It then refuses both rows, whichever its run takes,
before connecting to either, and goes on with the other rows. Each of the two rows' results says
`alice's VM i-… is also bob's in the roster: fix the roster`; `!status` shows them `unreachable`,
with that as their last error, even when that VM is stopped, as it does a row whose `instance`
names a VM tagged as another participant's (`alice's VM i-… is tagged participant=bob, not alice:
fix the roster's instance`; #1408), and `--start-stopped` neither starts
that VM nor works on it. A row whose VM a script can't tell is refused the same way, with the
reason, and never reached at a stored address: when EC2's read fails (for `status.py`, its region's
read) or isn't made (`status.py --no-ec2`), or, for a row named by its address, when EC2 shows its
VM in another region, shows no VM of the workshop's scope at that address, or shows another
participant's VM there. A roster that names no VM by its instance is run as before #917, at the
rows' addresses, with no EC2 read, but for two checks: `--start-stopped` reads EC2 anyway and
refuses a VM that two rows reach at two of its Elastic IPs, and `status.py`, which reads EC2 for
every row, flags such a VM too. `!start` and `!stop` (power.py) refuse a VM that two rows name for
a row whose other row isn't named too, and act on it once when both are. The fix is the roster's:
give each row its own VM. Usually the row named by its address is stale, because its Elastic IP was
released with its own VM and AWS gave that address to another: clear its `ip`, or relaunch it with
`launch.py --only <that row>`. Or a hand-over by hand left one row naming the spare it was given
and another still at the spare's address.

A row's `host` names a VM too, by its `participant` tag, where that is a login from before slugs
(`ws-<Login>`). If bob's login is `alice`, another row's slug, letter for letter (`Alice` isn't), a
VM tagged so is refused for alice's row, as one that two rows name, and neither row is launched or
given a spare: until that is corrected, `!launch all` is refused too, so name the other rows. A
deployer finds out whose the VM is, and corrects the wrong cell or tag (docs/ADMIN.md §3.3, step 2;
#1760). Where no VM of bob's has that tag any more, his `host` is the wrong cell, since a row keeps
it when its VM ends: `ws-bob` is right.

Each script writes the roster back atomically, only its own columns' changes, keeping
`roster.csv.bak`, every row and column. The roster contains personal data: keep it out of git
(`.gitignore` covers `roster*.csv`).

## 4a. The roster from the participants' channel: `roster_sync.py` (ADMIN §3.1a)

The admin bot runs it for `!roster sync`, `!roster add`, `!roster remove`, `!roster restore` and
`!roster rename` (ORGANIZERS §3.1). By hand, with the provisioner's key, which must be subscribed
to the channel, the fleet account's AWS profile for its EC2 check, and the channel's ID, `channel` in
the workshop's entry in `admin.toml`:

```bash
AWS_PROFILE=<profile> uv run --with boto3 python workshop/admin/roster_sync.py \
    --roster roster.csv --zuliprc provisioner.zuliprc --out-dir workshop/admin/out \
    --tag workshop=<ws> --tag zab-scope=<SCOPE> --region <region> \
    --sync <channel ID> --changes sync-changes.txt --dry-run
```

The dry run lists every change, one line each (`+` a row added, `~` a name or an
e-mail changed, `-` a row removed, `=` one left alone, `x` one excluded), and writes that list
to `--changes`. Then the same command without `--dry-run` writes the roster, only if the changes
it finds are still the listed ones; otherwise it refuses, and writes nothing. Each subscriber
without a row gets one, with a slug made from their Zulip name, unless their Zulip user ID is on a
row of another workshop (`--workshop-roster`) that is not excluded and records a VM (an `ip` or an
`instance`): such a subscriber gets no row, and the dry run names them on an `o` line (#1534). A row
matched by no subscriber is removed only while nothing is provisioned for it. `--remove SLUG…`,
`--restore SLUG…` and `--rename SLUG NEW` take the place of `--sync` and `--changes`: `--remove` and
`--restore` for one row or more (`--remove alice bob`), all or none, every row refused named on a
`refused:` line of its own (#1428); `--rename` for one. `--add SLUG CHANNEL` (#1534) takes the place
of `--sync`, with `--changes` as for it: a row for the subscriber that a sync leaves out by the row
`SLUG` of another workshop. On the server, pass the other workshops' rosters (`--workshop-roster
WS=ROSTER`, repeatable) and `--retired`, as for `roster_import.py` (§5), so that no slug is shared
between workshops. The module docstring has every rule.

## 5. Roster corrections: `roster_import.py` (ADMIN §3.1)

```bash
AWS_PROFILE=<profile> GH_TOKEN=… uv run --with boto3 python workshop/admin/roster_import.py \
    --roster roster.csv --input upload.csv --out-dir out --zuliprc provisioner.zuliprc \
    --org <org> --tag workshop=<ws> --tag zab-scope=<SCOPE> --region <region> --dry-run
```

The admin bot runs it for `!roster import`; it works the same by hand. It replaces the roster's
participant rows with the upload's input columns (`slug`, names, `email`, `repo`, `region`,
`notes`, `github`), keeps every column the scripts filled, and prints the diff. Empty `region`,
`repo` and `github` cells keep the recorded values. It refuses:

- duplicates, `zab-spare-N` slugs, and the reserved slugs of §4;
- a new row taking a slug another workshop on the server uses (`--workshop-roster WS=ROSTER`,
  repeatable) or a retired one (`--retired retired-slugs.txt`);
- a `region` other than the workshop's (`--region`);
- removing or renaming a row that has or had a VM (in the roster, whose `host` a teardown keeps,
  or in EC2), a participant on Zulip (`zulip_user_id`, `zulip_invite = joined`, or a user with
  its address), bots or a sandbox that its records show (a key in `--out-dir`, or a
  `zulip_channel_id`; #1561), an open invitation, a provisioned repository, or a recorded login
  with access or an invitation to it: remove such a row by hand after teardown. A bot or a
  `#<slug>-sandbox` found by name alone, with nothing recorded for the row, gets a `warning:`
  line and no refusal, where `roster_sync.py` keeps the row;
- changing the region of a row that has or had a VM;
- an e-mail change while an invitation to the old address is open that the provisioner's key
  lists, when the apply can't revoke it, or when another workshop's row has the address. The
  organizers' own invitations are not among them: the key sees only its own, and it sends none
  (#628). The organizers revoke theirs in Zulip (ORGANIZERS §1.5);
- any rebind: a new e-mail for a row on Zulip, or a new `github` whose recorded login has access
  to its repository or an open invitation to it (checked with `GH_TOKEN`).

Every check it cannot make refuses, including a Zulip listing in which someone hides their
address from the key. Without `--dry-run` it writes the roster atomically and keeps
`roster.csv.bak`.

## 6. Rollback

```bash
uv run python workshop/admin/push_config.py --roster roster.csv --uninstall
```

Runs `zab service uninstall` on every VM, with the environment of §2 step 4: it removes zab's
units, the bridge, the Codex daemon and the sentinel of `!vm` and `!restart` in DMs (#204). It
then removes the page-cache warm-up (§2.3). Where a unit's file is a link, or has another
link, `zab service uninstall` refuses and the bridge runs on (#1435), though the warm-up is
removed all the same, and the sentinel too unless what stands under its own unit's name isn't
zab's, the linked file or one that zab didn't write (#1648): as `agent`, stop the unit the row
names, remove its file, and run this again. Where anything else that zab didn't write stands under a
unit's name, a FIFO or your own file, it is left, and the row is `ok` with a note that names it
(#1648): its unit, if it was running, may run on. Stop it as `agent`, with the note's unit, here
`zab.service`. A row with an `instance` (#917) has its host key pinned under that ID, and its VM another
address at each start: give the one EC2 shows now. ORGANIZERS §7.1, *Over SSH by hand*, reads both, and
says where the key and the `known_hosts` of a workshop on the admin server are:

```bash
IP=<the VM's address>
A='-o HostKeyAlias=<its instance> -o CheckHostIP=no'   # A= alone for a row without an instance
PIN="-F /dev/null -o StrictHostKeyChecking=yes -o UserKnownHostsFile=workshop/admin/out/known_hosts"
PIN="$PIN -o GlobalKnownHostsFile=/dev/null $A"   # a key neither the agent's nor a default one: add -i <its file>
SSH="ssh $PIN -o ForwardAgent=no -o ForwardX11=no -o ClearAllForwardings=yes"
$SSH ubuntu@$IP 'uid=$(id -u agent) && sudo -u agent -H XDG_RUNTIME_DIR=/run/user/$uid systemctl --user stop zab.service'
# prints nothing; or `Failed to stop zab.service: Unit zab.service not loaded.`: it wasn't running
```

On a VM of a release before 0.2.27 only the sentinel's unit gives a note; `status.py` then shows
whether the bridge runs.

What a refused uninstall has done by then, through the bot (`!uninstall`, `!retire`) as by hand
with `push_config.py --uninstall`:

| On the VM | After a refused `uninstall` |
|---|---|
| the sentinel (`!vm` and `!restart` in DMs) | stopped and removed: `push_config.py` does it before `zab service uninstall`; as it was, still answering if it ran, where what stands under its unit's name isn't zab's: the linked file, or one that zab didn't write |
| the bridge, the Codex daemon, the jobs' slice, and running jobs | as they were |
| the page-cache warm-up (§2.3) | removed: `push_config.py` does it after, whatever came of the uninstall |

`zab service uninstall` run by itself on the VM changes nothing when it refuses. Once the linked
file is removed, a rollout brings the sentinel and the warm-up back.

The bots remain but do nothing; CLI use is unaffected. The VM's list of its
software and the `sage` wrapper that a rollout gave a VM from an image built before the wrapper
(#482) stay, so Sage keeps working as the agents' instructions describe it.

Should the wrapper itself break Sage on such a VM, this puts the image's link
back where a rollout replaced it (a newer image's own wrapper has no record, and is left alone);
fix the wrapper in the repository before the next rollout, which installs it again. As the
rollout does it: a fresh directory of `ubuntu`'s, readable by `agent`, the script run with `-I`,
and the directory removed, with `IP`, `A`, `PIN` and `SSH` set as in the block above:

```bash
d=$($SSH ubuntu@$IP 'd=$(mktemp -d /tmp/zab-sage.XXXXXX) && chmod 0755 "$d" && echo "$d"')
scp $PIN workshop/admin/sage_wrapper.py "ubuntu@$IP:$d/sage_wrapper.py"
$SSH ubuntu@$IP "cd / && chmod 0644 $d/sage_wrapper.py && sudo -u agent -H /usr/bin/python3 -I $d/sage_wrapper.py remove; rm -rf -- $d"
```

It prints `sage: restored /home/agent/.local/bin/sage as a link to
/home/agent/miniforge/envs/sage/bin/sage`, or why it left the file alone (`sage: nothing to
restore: …`, `sage: skipped: …`).

## 7. After the workshop

The admin bot's `!retire` ends the rows it names, one after the other, each through these steps
(ORGANIZERS §5.1); its separate verbs run them one at a time, for repairs (ORGANIZERS §5.8). By
hand, the same order, with `--only <slug>` at each step, and each step only once the row's last
one has succeeded: a row whose sync fails is not torn down.

1. **Start the VM, and wait until SSH answers:** `power.py --start --wait`
   ([`workshop/aws/README.md`](../aws/README.md), "Stopping and starting the fleet: power.py"). A
   VM that idle stop powered off can't be synced.
2. **Idle stop off:** `push_config.py --idle-stop 0` (§8), so that the VM doesn't stop midway.
3. **The waker off,** where the server's waker serves the fleet: `push_waker.py --config-dir …
   --remove --apply`, on the server (§9), so that nothing starts the VM again.
4. **Uninstall:** `push_config.py --uninstall` (§6): the agents stop, so no new work comes.
5. **Final sync** (§7.1).
6. **Export,** for a participant who asked for an archive (§7.2).
7. **Protection off,** for a kept VM at its month's end: `protect.py --off --roster roster.csv
   --only <slug>`, with the scope tags and the region, until EC2 shows it
   (`workshop/aws/README.md`): `--roster` refuses, nothing lifted, a VM a row outside `--only`
   names; without `--only`, `--off` would lift every VM's protection.
8. **Teardown:** `teardown.py --roster roster.csv --spares-file out/spares.json --only <slug>`,
   with the scope tags and the region (§7.3).
9. **The bots:** `zulip_provision.py --deactivate` (§7.3).

### 7.1 Final sync

```bash
uv run python workshop/admin/final_sync.py --roster roster.csv --dry-run
uv run python workshop/admin/final_sync.py --roster roster.csv
```

Before any VM is stopped for good or deleted, every participant's work goes to GitHub. For each
provisioned row, `final_sync_remote.py` runs on the VM as `agent`, read from stdin, and for the
checkout and each topic worktree it commits what isn't committed (unless a turn is running there;
never `.lake`, files over 50 MB or anything that looks like a credential, which are listed as
*left out*), pushes the branch and every other local branch, never forced, and writes
`TOPICS.md` on main: one row per Zulip topic and branch. The table ends with the path of a JSON
report in `out/`. A rerun is harmless (`clean`, `up to date`, `unchanged`): run it after the last
session, once turns have finished, since a worktree with a turn running is skipped and reported.
Session transcripts and files outside the repository don't go to GitHub: they stay on the VM, or
go into an export (§7.2). Each VM's sync runs under the idle-stop hold (§8). `final_sync.py`'s
module docstring has the details; `--strict`, the admin bot's mode, fails a row with a VM that it
would skip as not provisioned.

### 7.2 Exports

`export.sh`, run on a VM as `agent`, writes `~/export-<slug>.tar.gz`: `~/work` with `.git` and
any uncommitted changes, `~/.codex/sessions`, `~/.claude/projects` (the session transcripts) and
the agents' instructions. It **excludes every credential** (`~/.codex/auth.json`,
`~/.claude/.credentials.json`, `~/.config/zab/`) and the build trees (`.lake`, which holds a
whole Mathlib, `__pycache__`), and refuses to leave an archive that names a credential.
Participants have no SSH, so a deployer collects the archives, after the uninstall, so that no
turn is still writing, and before the teardown:

```bash
uv run python workshop/admin/collect_exports.py --roster roster.csv \
    --known-hosts workshop/admin/out/known_hosts --out-dir workshop/admin/out/exports --dry-run
```

then the same without `--dry-run`, or `--only SLUG`. For every provisioned row it runs:

1. `export.sh` on the VM as `agent`, read from stdin;
2. the archive fetched as `agent`, never as root (which would follow a link `agent` planted),
   into a 0600 file in a 0700 directory;
3. the check: the archive goes, read-only, to the sandboxed checker `archive_check.py`, in
   `zab-archive-check@.service` (ADMIN §1.2, `--checker-socket`). It re-packs a whole, canonical
   gzip tar, none of whose names goes through a link or is a credential's, into a new archive of
   regular files and directories only: symlinks listed in `SYMLINKS.txt`, names Windows can't
   take renamed and listed in `RENAMED.txt`. Only the new archive is kept, as
   `export-<slug>.tar.gz`; a refusal reaches the table with its reason. On a machine without the
   unit, every archive is refused;
4. the participant's own archive deleted.

What the stored archive is, and what is not claimed (a credential under another name, or inside
a nested archive), is stated once, in `archive_check.py`'s docstring. Step 5 stays by hand: give
each archive to its participant only, by DM on Zulip if it fits the upload limit, otherwise as a
private link, and delete the local copy once it is delivered. Keep `exports/` outside any synced
folder, like `out/`: the transcripts are the participant's private work. `collect_exports.py`'s
module docstring has the limits.

### 7.3 The bots, the VMs and the sign-ins

- **Sign-outs.** zab never handles agent credentials (CONTRIBUTING.md, rule 2), so no script
  signs a VM out of Codex or Claude: the participants do it themselves before the uninstall,
  with the CLIs' own `codex logout` and `claude auth logout` (an agent can run them for them).
  The teardown deletes the local tokens with the volume anyway, and the participants revoke the
  sessions themselves in their ChatGPT and Claude account settings afterwards.
- **The VMs:** `workshop/aws/teardown.py` terminates them, once per region, with `--roster` and
  `--spares-file`, and releases the Elastic IPs of those launched before #917; kept VMs are
  protected first (`protect.py`), and the teardown waits until EC2 shows it
  (`workshop/aws/README.md`). `--roster` refuses a VM that a row outside its `--only` names.
- **The bots:** `zulip_provision.py --roster roster.csv --zuliprc provisioner.zuliprc --deactivate`
  deactivates them, and their keys stop working. Each bot is the one whose e-mail its
  `out/<slug>/<kind>.zuliprc` holds (`--out-dir`), and it must carry the row's name; a mismatch
  or a missing file is reported and left alone, and so is a file that doesn't read: `--hold --only
  <slug>` in place of `--deactivate` writes it again, once the provisioner owns the bot (BOOTSTRAP
  §5.3); if the bot is deactivated already, delete the file. Only a bot's owner, here the provisioner, or an
  organization administrator can reactivate it, and it comes back with the same key: every copy
  of that key works again, the backups' and the old VM's included. When that isn't wanted, give new keys to the bots of each
  row that was reactivated, and to no other: `zulip_provision.py --only <slug> --no-rebind
  --regenerate-keys`, after the reactivation (`docs/ADMIN.md` §3.3). Without `--only`, it would
  give new keys to every active bot of the roster, and every running VM's bridges would stop
  answering until their next `push_config.py`.
- **The sandboxes and their history stay with the participants.** Someone who goes on with zab on
  their own machine creates their own bots, `zab init`, and subscribes them to those channels.

## 8. Idle stop

```bash
uv run python workshop/admin/push_config.py --roster roster.csv --idle-stop 60 [--only <slug> …]
```

Every workshop runs idle stop and the waker on every VM, from launch day to its end, and the
kept VMs keep both for their month: a VM runs only while it's used, powers itself off when idle,
and the waker starts it again when its owner writes to one of their bots (ORGANIZERS §4.2;
§9). **The waker first, then idle stop**, so that no VM stops without a way to wake it.

`--idle-stop N` (at least 10 minutes) installs `/usr/local/lib/zab/idle_stop.py` and the root
timer `zab-idle-stop.timer`, and the user `zab-monitor` that `status.py` reads as, which idle stop
doesn't count as a login (#507). Without `--tag`/`--wheel` only that step runs, after the owner
check: the bridge isn't touched or restarted. With a release, it runs last. `--idle-stop 0`
removes it all again, and records that idle stop was turned off on purpose:
`/etc/zab/idle-stop.off`, which the next `--idle-stop N` removes. `--idle-stop-default` (§2.4)
leaves such a VM off. A VM turned off with v0.2.16 or older has no record, but it keeps idle
stop's log, `/var/log/zab-idle-stop.log`: `--idle-stop-default` reads a VM with the log and no
timer as turned off on purpose too.

Once a minute it checks, and keeps the VM up while any of these holds: the VM has been up for
less than the timeout; a turn is running, at any age (a Codex
turn's row stays running until the store is mended and the bridge restarted, where its session,
detached, has settings that can't be read, #1628); a background job runs, whatever its load
(below); zab took a message in for its agents, or a turn started or ended, within the timeout; the 5-minute load average is 0.5 or more; someone is
logged in, or was within the timeout; a `push_config.py` or `final_sync.py` run holds it. Every
rollout writes `/run/zab-idle-stop.hold`, with an expiry an hour ahead, before its first change,
and removes it at the end, so no tick between its SSH connections can stop the VM; `final_sync.py`
holds each VM the same way around its sync (#370). A hold whose expiry can't be read counts for an
hour from the file's mtime, and none counts for more than a day from it (#1387). Anything else it can't
read keeps the VM up. Otherwise it runs `systemctl poweroff`, and the instance stops (`launch.py` and `protect.py` set
`InstanceInitiatedShutdownBehavior=stop`): the disk and the agents' sign-ins survive, and
the Elastic IP of a VM that has one. `idle_stop.py`'s module docstring has every rule.

- `journalctl -u zab-idle-stop` has one verdict a minute, and `/var/log/zab-idle-stop.log` a line
  when the verdict changes, for example from "stay up: zab active 3 min ago" to "power off: idle
  for 15 min (…)". "stay up: zab's newest activity is dated 42 min in the future", or "more than a
  day", means that the VM's clock was set back, or zab's store edited, since: idle stop doesn't stop
  the VM until the timeout after that date (#1387; ORGANIZERS §4.2).
- **A session whose settings in the bridge's store can't be read** (#1628), which takes a hand edit
  of the store: its topic says that `!detach`, then a mention, starts a new session. To keep the
  conversation in the topic, mend the row before the `!detach`, then restart the bridge
  (`!restart` in a DM to either bot, which interrupts running turns): the session goes on, with
  the messages held there. Without the restart `!status` fails as before, since the bridge goes by
  the row as it read it. After the `!detach`, `!attach` of it fails until the row is mended, and
  only a terminal goes on with it.
- To try it without stopping anything: `sudo /usr/bin/python3 /usr/local/lib/zab/idle_stop.py
  --minutes 15 --dry-run` on the VM. Over SSH it always says "stay up", with your login among
  its reasons ("logged in: ubuntu@notty" for a command sent over SSH, "ubuntu@pts/0" or the like
  in a terminal), because you are; its other reasons are still worth reading.
- **Background jobs** (#655; SPEC §7.14). An agent starts a job that outlives its turn with
  `zab job start`, which runs it as a transient unit `zab-job-<id>.service` of `agent`'s user
  manager. While one is active, the VM stays up even when the job sleeps or waits with the load
  under 0.5, and the verdict says "stay up: 1 background job running". Each job's own cap,
  `[jobs] max_hours` (12 hours by default, the unit's `RuntimeMaxSec`), stops it, and the
  timeout counts again after it ends, from the last minute's check that saw it running: its end
  post and its report turn, which is zab activity, come within that time when the post's first
  try goes out (a retry, at 15 or 31 minutes, can come after a shorter timeout, and then at the
  VM's next start). A job holds a VM for at
  most 12 VM-hours at the default `max_hours`. To find what holds a VM: `sudo systemctl --user
  --machine=agent@ list-units 'zab-job-*'`, or the topic's `!status`. No hold outlasts a cap: a unit holds only while it
  has been active for less than its own cap (`RuntimeMaxUSec`) and 15 minutes, and one without
  a cap (made by hand) never does, "(ignoring a background job without a time limit)"; and a
  `systemctl` that can't list the units holds the VM up ("background jobs unknown") until that
  has lasted the bridge's `[jobs] max_hours` (12 by default) and 15 minutes in a row, then
  "(ignoring background jobs unknown for 12 h 15 min)". Every release rollout gives a VM whose timer is on this rule: `--idle-stop-default`
  (§2.4) replaces its `idle_stop.py` and keeps its minutes.
- **The first boot's volume warm-up** (`aws_common.WARM_FIRST_BOOT`, #715) holds every VM up while
  it can still end: its marker `/var/lib/zab-warm.done` is missing, and `zab-warm-volume.service`,
  or cloud-init's last stage, which starts it, is running. A stop would cut it off for good. The
  verdict says "stay up: the first boot's volume warm-up is running". It holds no longer than 3
  hours from the boot (the warm-up takes about 15 minutes), so that a stage hung in `activating`
  can't hold the VM for good: past that, the verdict says "(ignoring the first boot's volume
  warm-up, unfinished after 3 h up)".

**The spares** (#715; ORGANIZERS §3.7) get their own idle stop, `idle_stop.py --spare --minutes N`,
from `spare_idle_stop.py` (`workshop/aws/README.md`), which the admin bot runs after `!launch …
spares=N` and after each `!start` of spares, with admin.toml's `spare_idle_stop` (10 by default).
By hand:

```bash
uv run --with boto3 python workshop/aws/spare_idle_stop.py --roster roster.csv --minutes 10 \
    --only zab-spare-1 --only zab-spare-2 --region <region> --tag workshop=<ws> \
    --tag zab-scope=<scope> --spares-file out/spares.json
```

A spare has no bridge yet, so no zab database, which `--spare` doesn't count as a reason to stay
up; every other rule above holds. Its verdicts go to `/var/log/zab-idle-stop-spare.log`, so that
the log that `--idle-stop-default` reads as "turned off on purpose" (§2.4) is never a spare's.
`push_config.py --adopt-spare` replaces the spare's timer with the row's: `--idle-stop N`
replaces it, `--idle-stop-default` replaces it where the row's waker is on and removes it
elsewhere, and a hand-over run with neither removes it (ORGANIZERS §7.2).

## 9. The waker: `push_waker.py`

The waker starts a participant's stopped VM when a message from them reaches one of their bots
([`workshop/waker/README.md`](../waker/README.md)). Opt a VM in before its idle stop (§8).
`push_waker.py` opts VMs in and out, a dry run unless `--apply`, in one of two modes. Never both
for one fleet: each bot takes one waker.

**On the admin server,** `--config-dir`, for a fleet the server made: the bot's `!waker on` and
`!waker off` (ORGANIZERS §4.2; ADMIN §3, action 5). By hand, as `zab-admin` on the server, with
the workshop's values from `admin.toml`:

```bash
sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -E -s \
  /opt/zab-admin/current/workshop/admin/push_waker.py --config-dir /var/lib/zab-admin/waker \
  --workshop <ws> --region <region> --tag workshop=<ws> --tag zab-scope=<SCOPE> \
  --roster /var/lib/zab-admin/ws/<ws>/roster.csv --keys /var/lib/zab-admin/ws/<ws>/out \
  --organizers-channel <alerts_channel> --only <slug>
# the dry run prints a line for each row's VM, its bots and its allowlist's counts, then the
# workshop's totals, never an address (#1088); --show-entry adds the whole entry as written.
# Then the same with --apply
```

- `--organizers-channel` takes the ID of the workshop's `#<ws>-fleet-alerts`, `alerts_channel` in
  `admin.toml`: the channel where a failed wake is posted.
- `--remove --only <slug>`, with `--workshop`, `--roster` and `--config-dir`, opts a VM out, with
  no AWS call.
- An opt-in is refused whole, nothing written, when a row's zuliprc in `--keys` is missing or is
  one no client can use (#1489): with its copy that bot would wake nothing, and a copy that
  doesn't parse would stop its workshop's waker. The refusal names
  the row or its file, and what is wrong; `zulip_provision.py --hold --only <slug>` writes the
  file again.
- `--refresh --only <slug>`, with the options above but `--organizers-channel`, copies a row's two
  keys again from `--keys` if its waker is on, and changes no entry; the waker then restarts:
  `!rollout`'s first step (#1489; ADMIN §3, action 4). A row with such a zuliprc keeps its copies.
- The waker knows a row's Zulip ID only from the last run that named the row: run it again for
  the rows that `zulip_provision.py` has bound since (ORGANIZERS §3.5).
- The waker restarts itself on the new config.
  [`workshop/adminserver/README.md`](../adminserver/README.md) has the rest: the lock that
  serializes the runs, and why they run as `zab-admin`, never root.

**In direct mode,** on a host of its own, for a fleet run without a server: the waker's own
README has its install and its runs of `push_waker.py`.

## 10. Trust stores on a VM from an older image: `trust_fix.py` (#816)

A VM keeps the trust stores of the image it was launched from. On an image built before #816,
such as the one of Oct 19, these hold emSign ECC Root CA - G3, whose intermediates' keys are
compromised (#671):

- **its uv,** through which every `!rollout` installs the bridge's dependencies, unhashed. Until
  #1413 an image took the newest uv at its build, so one built before 2026-10-20 has one older than
  0.13.4 (the Oct 19 image has 0.13.1 or 0.13.2);
- **certifi 2026.7.22** in `~/venv`, `/opt/certbot` and lean-lsp-mcp's environment, and in the
  bridge's until its next `!rollout`;
- **with Sage, miniforge's** certifi, `ca-certificates` and pip;
- **the system's `ca-certificates`,** until its unattended upgrades install
  20260816ubuntu0.24.04.1.

On an image built before #882, **Claude Code's managed settings**,
`/etc/claude-code/managed-settings.json`, lack `CLAUDE_CODE_CERT_STORE=system`. The requests
that take Claude Code's own CA list then trust its bundled roots as well as the system store.
Those images' Claude Code, 2.1.283, has G3 among its bundled roots (#859), until a rollout of
v0.2.22 or later brings it to that release's pin: 2.1.311, and 2.1.358 since v0.2.29, in neither
of which a byte search found any of G3's forms (DECISIONS, 2026-12-07 and #1939's G3 row of
2026-12-27).

On an image built before #1413, those settings also lack `DISABLE_UPDATES=1`, by which `claude
update` and `claude install` refuse: there an agent can move the VM's Claude Code off the
release's pin, until the next rollout brings it back.

A VM from a newer image has none of these problems. `trust_fix.py` gives an older VM the newer
image's versions. On each VM it runs `trust_fix_remote.py` as root, over SSH with the host key
pinned:

1. `ca-certificates`. Where it is older, an `--apply` first runs the release's `apt_repair.py`,
   as a rollout does (§2.2, #947): an Oct 19 VM's expired Macaulay2 source fails every
   `apt-get update`, and the rollout that removes it comes after this fix. Its line comes under
   the table, after `<slug>: the apt source, before ca-certificates' apt-get update:`, but
   for `apt: nothing to repair`. A repair that failed reads `FAILED: apt: …` there, or
   `FAILED: TimeoutExpired: …` when it was cut off after 900 s, and asks for a rerun. It waits
   for dpkg's lock as in a rollout, 2 minutes at most, before apt's own waits. Whatever
   it says, the update runs, and one that still fails is `FAILED: apt-get update: …` as before;
2. uv, which becomes deploy.sh's pin, checked against its SHA-256;
3. certifi, by uv.lock's hashes, in `~/venv`, `/opt/certbot` and each uv tool's environment that
   has one. The check reads them all. A later `!rollout` re-resolves the bridge's dependencies,
   certifi's newest among them, so it neither undoes this nor trips on it;
4. conda's two environments, by their prefixes, with conda trusting the system store. conda
   also updates openssl (its `aggressive_update_packages`), and its solver may move other
   packages in the `sage` environment;
5. Claude Code's managed settings: `CLAUDE_CODE_CERT_STORE=system` and, since #1413,
   `DISABLE_UPDATES=1` merged into their `env`, as the image and the first boot write them. Every other key stays (`DISABLE_AUTOUPDATER`,
   `disableClaudeAiConnectors`), and the file is replaced whole, mode 0644;
6. then the image's smoke-test check. It also reads those two keys, and checks that `agent` can read
   a certificate from `/etc/ssl/certs`: with the store empty or unreadable, Claude Code falls
   back to its bundled roots.

Each step changes only what is older, missing or different from the image's, so a rerun changes
nothing. A dry run unless `--apply`.

**What step 5 covers** (#882): only the requests that take Claude Code's own CA list. On
2.1.283 these were seen to include the messages API and its settings fetches, all to
`api.anthropic.com`. Those requests then trust the system store alone, unless it is empty (step
6). By a reading of 2.1.283's bundle, a request that doesn't take the list, such as a plain
`fetch`, gets the bundled roots, G3 among them; which of its requests those are wasn't
established. The rollout moves Claude Code to the release's pin, 2.1.311 from v0.2.22 and 2.1.358
from v0.2.29, in neither of whose binaries a byte search found any of G3's forms (#859 and #1939's
G3 row; DECISIONS, 2026-12-07 and 2026-12-27). What the setting does on 2.1.311 is in DECISIONS'
verification log, #1328's T1 and T2 row (2026-12-07). The step doesn't
touch Codex: with no CA variable set, as on the image, each of its API connections probed reached
its host only through the system store, on 0.157.1 (#859), on 0.169.1 (the same T1 and T2 row)
and on 0.177.3, the pin from v0.2.26 to v0.2.28 (DECISIONS, #1532's row of 2026-12-24), in whose
package none of G3's forms searched was found (#1517's G3 row of 2026-12-12), nor in that of
0.180.0, the pin since, whose connections weren't probed (#1939's G3 row of 2026-12-27). Claude
Code processes started after the step read the setting, the bridge's turns and interactive
sessions alike (seen on 2.1.283). It isn't known whether a `claude` already running picks it up,
so restart one.

**Through the admin bot** (#992; ORGANIZERS §4.4), in the workshop's organizers channel, with
no shell on the server: `!trust-fix all`, or slugs. Its plan's dry run is this script's run
without `--apply`, its approval the `--apply`, each as the bot's user with the fleet key, as
below, and with `--admin-bot`: the dry run then exits 0 once its table is printed, so that a row
`not reached` is shown in the plan rather than refusing it; the bot also passes
`--start-stopped 6 --region R --scope-tag K=V…` (#995; §2.4, as `push_config.py`'s), so the
apply starts a stopped VM for its fix, six at a time, and stops it again once it is done, unless
it was used since its start, its use can't be read, or its fix may still be running there (cut
short, or apt-get killed mid-install; `FixResult.held`): then it is left running, its row says
why, for its idle stop where that is on (a VM never rolled out has none) and otherwise until it
is stopped; a `power` column and a line under the table say what became of each. A VM whose
other commands under the table look into it over SSH (conda's transactions, the managed
settings) is stopped again all the same, and those commands then begin with `!start <slug>`
(#1031), so that a conda-forge outage, say, leaves no VM up; where that stop failed, they say
so, and begin with `!start <slug>` all the same: the stop may have reached EC2. The reruns it prints are
`!trust-fix <slugs>`, and the other commands it prints, a deployer's,
start `sudo -u zab-admin`, for a shell on the server. With `--apply`, it prints a line per VM as
it ends, `done: <slug> (<address>): <check> (<cells>)`, before the table: the bot's progress
message shows the latest, and its deadline (60 minutes, or 2.5 minutes a row above 24) keeps the VMs done. The bot refuses it beside a `!rollout` or
`!final-sync` of the same workshop, and those beside it (ADMIN §2.4 step 5). It doesn't take
`--upgrade-left-pips`: that stays a hand run. The rest of this section reads the same for it.

**By hand, first start the VMs:** a stopped one is `not reached`, unless the run has
`--start-stopped` (above). During a workshop, `!start all` through the bot (ORGANIZERS §2.4), or
start only the rows you name; idle stop stops them again later.
Each `--apply` holds off the VM's idle stop while it works there (below). A spare is no roster
row: it gets the fix after its `!adopt-spare`, with `--only <its slug>`. Until then its uv is the
old one, and the adoption's own rollout went through it.

**Not during a `!rollout` or `!final-sync` of the same workshop:** a hand run doesn't take the
bot's lock, as `!trust-fix` does. The idle-stop hold, `/run/zab-idle-stop.hold`, is one file per
VM for all of them, so whichever run ends first removes it for both. `!plans` on the workshop's
bot answers `No plan is pending on this bot.` when none is applying.

**One run at a time on a VM:** each run of the remote half, a dry run included, holds a lock,
`/run/zab-trust-fix.lock`, for as long as its process lives. A dropped SSH doesn't end it. A
second run on that VM refuses at once and changes nothing: its row reads `a repair is still
running here (its lock is held): nothing done`. So no command this script prints can start a
repair beside another one. An `--apply`'s idle-stop hold lives inside that lock: the remote
half writes it once it has the lock, renews it before each step, and removes it before the
lock goes. No other run of this script touches it. A run killed leaves it, and idle stop
ignores it from its expiry, an hour on.

**By hand on the admin server,** in a shell there (BOOTSTRAP §3.6), once per workshop, when the
bot can't: the same runs, without `--admin-bot`. `--region` and a `--scope-tag` per scope tag
(`workshop=<ws>`, `zab-scope=<SCOPE>` and each of `[global] tags`, as the bot passes them) read
the VMs from EC2, which a roster that names any VM by its instance needs (§4, #917); the
server's venv has boto3. The dry run:

```bash
WS=<the workshop>
sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -E -s \
  /opt/zab-admin/current/workshop/admin/trust_fix.py --roster /var/lib/zab-admin/ws/$WS/roster.csv \
  --known-hosts /var/lib/zab-admin/ws/$WS/out/known_hosts \
  --region <region> --scope-tag workshop=$WS --scope-tag zab-scope=<SCOPE>
```

It prints one row per VM. A VM of the Oct 19 image with Sage reads like this (the table is wide):

```
participant  host          ca-certificates                   uv                            venv                                 certbot                              uv tools                                                                                  conda                                                                                                                     claude store             check
alice        203.0.113.10  20260816ubuntu0.24.04.1, current  0.13.2: would install 0.13.7  2026.7.22: would install 2026.10.23  2026.7.22: would install 2026.10.23  lean-lsp-mcp 2026.7.22: would install 2026.10.23; zulip-agent-bridge 2026.10.23, current  base would update ca-certificates, certifi, pip and openssl; sage would update ca-certificates, certifi, pip and openssl  unset: would set system; DISABLE_UPDATES unset: would set 1  FAILED
```

- **`ca-certificates`** reads `20260601~24.04.1: would upgrade` where unattended upgrades haven't
  run yet.
- **`conda`** reads `absent` without Sage.
- **Under `uv tools`,** the bridge's reads `zulip-agent-bridge 2026.7.22: would install 2026.10.23`
  on a VM with no rollout since its launch. A tool an agent installed without certifi reads
  `<name> no certifi`.
- **`claude store`** reads `system, current` on a VM from an image built since #1413, or once
  step 5 has run. Where `DISABLE_UPDATES` isn't `1`, the cell goes on with it: a VM from an image
  built since #882 but before #1413 reads `system, current; DISABLE_UPDATES unset: would set 1`,
  then `system, current; DISABLE_UPDATES unset -> 1`, and one from an older image, as above,
  `unset: would set system; DISABLE_UPDATES unset: would set 1`. Where the key holds another value, it reads that value, as in
  `bundled,system: would set system`. Where there is no file at all, it reads
  `absent: would set system; DISABLE_UPDATES absent: would set 1`, then `absent -> system;
  DISABLE_UPDATES absent -> 1`: the file step 5 creates holds only those two keys, and the image's
  other three, `DISABLE_AUTOUPDATER`, `disableClaudeAiConnectors` and `cleanupPeriodDays`, are
  still missing. The image always writes the file, so it was removed on that VM. Under the
  table, `<slug>: Claude Code's managed settings were missing` gives the command, over the same
  pinned SSH, that puts the image's file in its place; then the dry run. Where a rollout has
  created the file since, with `cleanupPeriodDays` alone (§2, step 2), both keys read `unset`
  instead, without that command: remove the file there, and the dry run gives it.
- **A VM that can't be reached** reads `not reached: ` and why under `check`: what EC2
  says when its address couldn't be read (#917), such as `not reached: alice's VM i-… is
  stopped: it has an address only while it runs` for a stopped VM named by its instance, or
  EC2's read that failed; ssh's error when an address was read but the connection to it
  failed (`not reached: ssh: …`), such as a stopped VM at its Elastic IP. A row the roster
  names wrongly reads its refusal instead (§4, "One VM, one row"), such as `alice's VM i-… is
  also bob's in the roster: fix the roster`: never `not reached`, as no start cures it.

Under the table, each failed VM's check lists the bundles that hold the root, such as
`DISTRUSTED emSign ECC Root CA - G3: /home/agent/venv/lib/python3.12/site-packages/certifi/cacert.pem`,
and `FAILED: claude: CLAUDE_CODE_CERT_STORE is unset in /etc/claude-code/managed-settings.json`
(or `DISABLE_UPDATES is unset …`, where only that key is missing) until step 5 has run.
The last line reads `<n> VM(s) reached (dry run: nothing changed)`, with `; not done: <slugs>` for
those not reached. Then the same command with `--apply` at the end. A VM takes a minute or a
few, most of it in conda's two installs; six at a time (`--parallel`). Its row then reads:

```
alice        203.0.113.10  20260816ubuntu0.24.04.1, current  0.13.2 -> 0.13.7  2026.7.22 -> 2026.10.23  2026.7.22 -> 2026.10.23  lean-lsp-mcp 2026.7.22 -> 2026.10.23; zulip-agent-bridge 2026.10.23, current  base updated; sage updated  unset -> system; DISABLE_UPDATES unset -> 1  ok
```

The last line reads `<n> VM(s) fixed and checked`, and the exit status is 0.

- **A cell that starts `FAILED`:** it gives the step's error, and the other steps went on. An
  exception in a step is that step's `FAILED: <exception>`.
- **`blocked, nothing installed: <store> still holds a distrusted root`:** that step would
  download through a store that an earlier step should have fixed, but didn't. uv's and conda's
  steps wait for `/etc/ssl/certs`, and certifi's wait for uv.
- **`FAILED: apt-get update: E: Could not get lock …`** or **`FAILED: apt-get install: E: Could
  not get lock …`** under `ca-certificates`, with `blocked` after it: the VM's unattended
  upgrades hold apt's lock, as they do soon after a boot. apt waited 300 s for it. Rerun in a
  few minutes.
- **`FAILED: apt-get install killed after 900 s, maybe mid-install`:** dpkg may be left
  half-configured. Under the table, `<slug>: to see what still runs there …` gives exact
  commands, over the same pinned SSH (as `zab-admin` when you ran this so):
  - **the look.** Its first line reads `none running` only when no run holds the VM's lock and
    none of the remote half (`/usr/bin/python3 -I -`), apt, dpkg, conda, `uv pip install`,
    the apt source's repair (`apt_repair.py`) or its `apt-mark` runs. Otherwise it reads `a repair is still running here (its lock is held)`, or `no repair
    holds the lock, but these still run:`, since an apt-get killed can leave a dpkg running on.
    Either way, the processes follow, each with its PID and how long it has run. Run the look
    until it reads `none running`;
  - **`sudo kill PID`,** for one that never ends: put the PID from the look's list in place of
    `PID`. Kill what the remote half waits on first (a conda, an apt-get), then the remote half
    if it still doesn't end, then run the look again;
  - **`sudo dpkg --configure -a`,** once the look reads `none running`.

  Then rerun.
- **`FAILED: base: …` or `FAILED: sage: …` under `conda`:** conda's own error. conda has no
  timeout here, since a kill would reach sudo, not conda. Under the table come the look and the
  kill, then two more commands:
  - that environment's transactions, `conda list --revisions -p <prefix>`;
  - if the last transaction is this run's and the environment no longer works (`sage` doesn't
    start), the one that goes back to the transaction before it: `conda install -y --revision N
    -p <prefix>`, with conda trusting the system store as step 4 does. Put the number of the
    transaction before this run's in place of `N`.

  Then rerun.
- **`FAILED: /etc/claude-code/managed-settings.json left as it is: …`** under `claude store`:
  the file isn't a JSON object, or its `env` isn't one, so step 5 didn't touch it. The image
  never writes such a file. Under the table, `<slug>: Claude Code's managed settings, which
  step 5 left as they are:` gives two commands over the same pinned SSH:
  - the look, `sudo cat /etc/claude-code/managed-settings.json`, which prints the file;
  - the one that puts the image's file in its place, with its five keys:
    `DISABLE_AUTOUPDATER`, `DISABLE_UPDATES`, `CLAUDE_CODE_CERT_STORE`,
    `disableClaudeAiConnectors` and `cleanupPeriodDays`. Run it only once you know what the
    file held: anything else in it goes.

  Then the dry run, whose `claude store` reads `system, current`.
- **`FAILED: claude: agent reads no certificate from /etc/ssl/certs`**, under the table: the
  system store is empty, or `agent` can't read it, and Claude Code then falls back to its
  bundled roots. No step changes the store's files. On the VM, `sudo update-ca-certificates
  --fresh` rebuilds them from the installed `ca-certificates`; then the dry run.
- **`cut after 3000 s, and it may still be running there`**, or **`connection lost after the
  run began, and it may still be running there`** (ssh's own exit, once the hold had worked),
  or **`a repair is still running here (its lock is held)`**, under `check`: this script stopped
  waiting, or another run holds the VM's lock, and that run may go on. Such a VM is in no
  rerun command. The last lines read `May still be running on <slugs>: …` with its dry run: run
  the look under its name until it reads `none running`, then that dry run. A run that never
  ends: the kill under its name, as above. Another `--apply` meanwhile is refused on the lock
  in any case.
- **The rerun:** the last lines read `Not done on <slugs>: …`, then the exact command: this one,
  with `--only` for each VM that wasn't reached or whose step was blocked or failed, but none
  that may still be running. `!start` the VMs not reached, fix any other cause, then paste it.
- **`ok, <n> left (README §10)`** under `check`: what the steps own is fixed, but the check also
  read software an agent installed, which no step installs, and found the root there. In the
  image's own environments certifi's bundle was the only file holding it, so anything else
  holding it came later. Under the table, `<slug>, left: …` names each one:
  - **`a pip in <env>`**, in `~/venv` or a uv tool's environment. The last lines offer this
    script's own `--upgrade-left-pips`, with `--only` for those VMs: it upgrades each such pip to
    26.2.2 or newer, as agent, through uv, from PyPI, unhashed. It is the participant's
    environment: run it, or leave it and record it in the workshop's organizers channel. It is
    offered only where uv and uvx are 0.13.4 or newer: elsewhere the last lines say so, and an
    `--apply` has to bring uv to 0.13.7 first.
  - **`a uv-managed CPython`**, which uv downloaded for a project that asked for another Python.
    uv won't change its base environment without `--system --break-system-packages`, and the
    projects that use it would break if it went. Leave it, and record it.
  - **`other software`**, such as a package's own bundle (grpcio's `roots.pem`). Leave it, and
    record it.

  These don't fail the run: its exit status is about what the steps fix. An emptied
  `~/.local/share/uv/python`, with only uv's own dot files, isn't read.

Nothing printed for you to paste holds text from a VM. The commands are fixed literals with the
roster's address, and VM text in the table is on one line, with what doesn't print escaped.

A dry run afterwards reads `…, current` in every cell and exits 0. Under `check` it reads `ok`,
or `ok, <n> left` where an agent's software was left. The next `!rollout` then installs the
bridge through uv 0.13.7.

**For a fleet run without a server:** from a checkout, the dry run, then the same with `--apply`:

```bash
AWS_PROFILE=<profile> uv run --with boto3 python workshop/admin/trust_fix.py --roster roster.csv \
  --region <region> --scope-tag workshop=<ws> --scope-tag zab-scope=<SCOPE>
```

with a `--scope-tag` for each of the fleet's scope tags, as `status.py`'s `--tag` (§3). It uses the
pinned `out/known_hosts` of §0. A roster that names no VM by its instance (§4) needs only
`uv run python workshop/admin/trust_fix.py --roster roster.csv`.

## See also

- [`docs/ORGANIZERS.md`](../../docs/ORGANIZERS.md): the same steps through the admin bot; its §7
  is the manual fallback, and its §7.2 a spare handed over by hand.
- [`docs/ADMIN.md`](../../docs/ADMIN.md): the design; its §3 maps each bot command to these
  scripts, and its §1.7 covers backups and recovery.
- [`docs/BOOTSTRAP.md`](../../docs/BOOTSTRAP.md): the admin server's setup, with the dedicated key
  (§2.1), the provisioner (§5.1), a server that may be compromised (§13.3) and the secrets
  bundle (§14).
- [`docs/NEW-WORKSHOP.md`](../../docs/NEW-WORKSHOP.md): a new workshop on the server.
- [`docs/quickstart.md`](../../docs/quickstart.md): the participants' side.
- [`workshop/adminserver/README.md`](../adminserver/README.md): deploying, and "Backups and
  recovery".
- [`workshop/aws/README.md`](../aws/README.md): the VMs: launch, power, protection, disks and
  teardown.
- [`workshop/waker/README.md`](../waker/README.md): the waker, in either mode.
- [`workshop/ami/README.md`](../ami/README.md): the image the VMs boot from.
