# Bootstrapping an admin server

For the deployer, who runs every step · Sources: [ADMIN](ADMIN.md) §1, §2.1, §2.9 and §5; [`workshop/adminserver/README.md`](../workshop/adminserver/README.md) ("the adminserver README" below) and `workshop/adminserver/deploy.sh`; the admin end-to-end harness, which bootstraps a test server for real (`tests/e2e/admin/harness/setup.py`, `aws_rig.py`, `admin_toml.py`, `zulip_rig.py`); [ORGANIZERS](ORGANIZERS.md) §1

This is the one-time bootstrap of a zab admin server (ADMIN §1), with the current release, in the AWS account that runs the workshops' fleets. **It sets up the server and one first workshop:**

- **The server** and its global admin bot, `Workshop admin`, in `#zab-admins`.
- **The first workshop, `<WS>`:** its admin bot, its two channels and its entry in `admin.toml`, made by hand here. The server's configuration holds at least one workshop, and `!new-workshop` copies a new workshop's settings from an existing one (`like=`), so the first can't come from it.

**Every later workshop** comes from a global admin's `!new-workshop` on `Workshop admin`, in `#zab-admins` (ADMIN §2.9; §7.3 below), then the organizers' runbook ([`docs/ORGANIZERS.md`](ORGANIZERS.md)), entirely on Zulip. `!new-workshop` creates the workshop's bot, channels, key pair and entry itself, so make no bot or channel for a later workshop while you follow this runbook (§5.3, §5.4). Its AWS side is its region's (§6.1), set up once per region, never per workshop; a region added after the bootstrap follows §6.5.

**Who runs what.** You, a deployer (ADMIN §2.1), run every step from your own machine, "the laptop" below:
- the AWS CLI, with a profile of the account's owner, which may create the server, its role and policies, and each region's fleet resources (ADMIN §1.1, §5);
- the Zulip web UI, as an owner of the Zulip organization.

No coding agent runs any of it, and none of it runs on a machine where coding agents run: such a machine holds no credential of the deployment and has no network path to the server (§3.1 says why).

**Order.** [Before you start](#before-you-start) comes first: §6.1 needs the workshop image, and §7 the GitHub organization and the files host's address. Steps 1–8 then need only those and your choices. Step 9 needs the release you deploy, a final tag `vX.Y.Z` that you review and sign. Steps 10–12 follow it.

**Conventions.**
- `<…>` is a value you choose or read off a previous step. In the shell blocks, most sit in a variable assignment at the top of their step (`NAME=<name>`), where one left in by mistake is a syntax error, never a wrong value.
- The commands use bash. §0's variables (`$P`, `$RS`, `$HOST`, `$SCOPE`, `$WS`, `$WR`) are used throughout: set them again, with §0's block, in every new terminal. Variables set in one step (`$SG`, `$I`, `$ALLOC`) are reused in the next. If you lose the shell, §3.7 finds every ID again from its tags.
- **A command that asks for something runs on a line of its own:** a passphrase (`ssh-keygen`, `ssh-add`, `age`), ssh's host-key question, the token's `read` (§8.1), or `deploy.sh`'s pager and its `Type vX.Y.Z to …` (§11). It reads the terminal, so a paste that goes on past it answers it with the paste's next line, or loses that line. Paste such a command alone, answer it, then paste the rest. The steps that prompt say so.
- **The laptop** is the machine you run this from, which holds `~/zab-admin` and the dedicated key (§2.1): a desktop serves as well, and a second machine of yours is set up with §15. From §2.1 on, run every step in §2.1's terminal, whose agent holds that key alone.

## Contents

- [Before you start](#before-you-start)
- [0. The values you choose](#0-the-values-you-choose)
- [1. Prerequisites on the laptop](#1-prerequisites-on-the-laptop)
- [2. SSH tag signing](#2-ssh-tag-signing)
- [3. AWS: the server, in `$RS`](#3-aws-the-server-in-rs)
- [4. DNS](#4-dns)
- [5. Zulip, in the web UI](#5-zulip-in-the-web-ui)
- [6. AWS: each region, once](#6-aws-each-region-once)
- [7. `admin.toml`](#7-admintoml)
- [8. The secrets and the trust files](#8-the-secrets-and-the-trust-files)
- [9. The release: review and sign it](#9-the-release-review-and-sign-it)
- [10. The role's policies, rendered on the laptop](#10-the-roles-policies-rendered-on-the-laptop)
- [11. `deploy.sh --bootstrap`](#11-deploysh---bootstrap)
- [12. First checks](#12-first-checks)
- [13. Rollback, and what never to do](#13-rollback-and-what-never-to-do)
- [14. Secrets between uses](#14-secrets-between-uses)
- [15. A second deployer machine](#15-a-second-deployer-machine)
- [16. Replace a secret on a running server](#16-replace-a-secret-on-a-running-server)
- [17. A lost or suspected key](#17-a-lost-or-suspected-key)

## Before you start

You need these, in this order: each is a prerequisite of a step below. The files host is the one that fits inside this runbook, after §2.1 and before §7. The image and the quotas take longest, so start them early.

1. **A Zulip organization** of which you are an owner: the workshops' Zulip. §5 sets up its accounts, bots, channels and settings. The workshops so far ran on Zulip Cloud's Standard plan, under its academic sponsorship ([SPEC §4.1](SPEC.md#41-organization)); whether a deployment needs it, for its bots, members and uploads, is not checked yet (ADMIN §9, V14).
2. **A GitHub organization you own,** for the participants' repositories: `<GITHUB_ORG>` (§0), `github_org` in §7.2, the resource owner of the server's token (§8.1), and the one organization the files host serves (item 6). The admin bot passes `github_org` to every rollout as the bridges' `refserve_owner`, so that they publish their turns' snapshots for its repositories (#693).

   **Its settings** (#714), which an owner of the organization sets once, under its *Settings → Member privileges*. Participants are their own repository's admins (`provision_repos.py`, `workshop/admin/README.md` §1b):
   - **Repository deletion and transfer:** allowed for members with admin permissions. Whether that covers the participants, who are outside collaborators with admin, not members, rests on GitHub's documentation alone, a VERIFY item (DECISIONS, the verification log): a participant's admin should be able to delete their repository, or transfer it to their own account.
   - **Repository visibility change:** allowed. A participant who can transfer their repository can make it public anyway.
   - **Outside collaborators:** nothing to set. Anyone with admin access to a repository can invite them, and only GitHub Enterprise Cloud can restrict that to owners (GitHub's *Setting permissions for adding outside collaborators*).
   - **Paid seats:** on a paid plan, such as Team, each outside collaborator on a private repository takes a paid seat, counted once however many repositories they reach (GitHub's *About per-user pricing*). The participants are outside collaborators themselves, so each takes one, and so does each collaborator they add. On the Free plan, none does.
3. **An AWS account** for the server and every workshop's fleet, with a profile of its owner on the laptop (`P`, §1). Read its quotas now (§6.4): an increase can take days.
4. **A domain** whose DNS you control, for the server's name (`HOST`, §4) and the files host's (`<FILE_SERVER_URL>`).
5. **The workshop image,** built once in that account with [`workshop/ami/README.md`](../workshop/ami/README.md), before §6.1, which copies it into each region. The build takes about 70 minutes, and its smoke test some more. It can run while you do §1–§5.
6. **The files host,** set up with [`workshop/files/README.md`](../workshop/files/README.md) after §2.1, whose key and agent its SSH steps use, with §0's `HOMEIP`, and before §7, whose `admin.toml` names its address as `refserve_url`, an `https://` URL that the loader requires. It serves one GitHub organization, `<GITHUB_ORG>`: its `ZAB_FILES_ORG`, which its §3 writes, and the organization of its token and of its selftest's scratch repository. Its bootstrap needs `gh`, signed in on the laptop, to be able to make a private repository in `<GITHUB_ORG>` and be admin on it, which an owner of the organization is: the scratch repository's block makes it, turns off its Actions, and checks that first (#1181). Otherwise, an owner makes that repository as the block does, and grants the account Admin on it. The block takes a repository that is there already only as it makes it, so a mistyped name never changes a participant's. Every workshop whose `refserve_url` is this host has that organization as its `github_org`; a workshop of another organization needs a files host of its own.
7. **The admin server:** this runbook, §0 to §12.

After it, the first workshop's organizers take over with [`docs/ORGANIZERS.md`](ORGANIZERS.md). Every later workshop starts with `!new-workshop` ([`docs/NEW-WORKSHOP.md`](NEW-WORKSHOP.md)).

## 0. The values you choose

| Value | What | Suggested |
|---|---|---|
| `P` | the AWS CLI profile of the account's owner (§1) | |
| `RS` | the server's region | the region of most of your workshops |
| `HOST` | the server's DNS name: the console's address (ADMIN §4), and ssh's and `deploy.sh`'s host | `admin.` and your domain |
| `SCOPE` | the fleet's scope: every resource of every workshop carries `zab-scope=<SCOPE>` (ADMIN §5) | a short name of your organization, `a-z` and `-` |
| `WS` | the first workshop's name: `a-z`, `0-9` and `-`, at most 47 characters, never reused (ADMIN §2.9). `<WS>` in tables and the template, `$WS` in commands | |
| `WR` | the first workshop's region, set up in §6.1 | |
| `<GITHUB_ORG>` | the GitHub organization of the workshops' repositories, which you own ([Before you start](#before-you-start), item 2): `github_org` in §7.2, the resource owner of the server's token (§8.1), and the files host's `ZAB_FILES_ORG` (its `<org>`) | |
| `<FILE_SERVER_URL>` | the files host's address, `https://` and its name ([`workshop/files/README.md`](../workshop/files/README.md)): `refserve_url` in §7.2 | `https://files.` and your domain |
| `<name>` | the server's own tag, `zab-admin=<name>`, on its instance, volume, Elastic IP and security group (ADMIN §1.1) | `prod` |
| `<key-pair>` | the EC2 key pair, in `$RS`, of the dedicated key (§2.1) | `zab-deployer` |
| `MYCIDR` | the one address the server admits SSH from: your laptop's public IPv4, as `/32`. Never an agent machine's: on a network you share with one, the SSH steps run from another network (§3.1). It changes every few hours, so §3.1's refresh sets it again before each SSH step | set on the laptop: `MYCIDR="$(curl -fsS https://checkip.amazonaws.com)/32"` |
| `HOMEIP` | the public IPv4, as `/32`, of a network you share with a machine where coding agents run, such as your home's: §3.1's refresh refuses it, and refuses to run without `HOMEIP` | set on that network, before you leave it: `HOMEIP="$(curl -fsS https://checkip.amazonaws.com)/32"`; if you share no network with one, `HOMEIP=none`. §3.1's script keeps it in a file instead, `~/.config/zab/homeip`, which its `--record-home` writes on that network, again whenever home's address may have changed |
| `<acct>` | the account's ID, only to compare with what `aws sts get-caller-identity` prints (§1); the other commands here leave it out of what they print when they succeed | |
| `<email>` | the principal of your line in `allowed_signers` | your `git config user.email` |
| `V` | the release you deploy: a final `vX.Y.Z`, whose commit you review and sign (§9) | the newest release |
| Global admins | you and the lead organizers, by Zulip user ID (§5.5): every admin bot obeys them (ADMIN §2.1) | |
| Zulip IDs | users, bots and channels, read back in §5.6 | |

Set the first six in every terminal you use for this runbook:

```sh
P=<aws-profile>; RS=<server-region>; HOST=<host>; SCOPE=<scope>; WS=<first-workshop>; WR=<its-region>
```

**The dedicated key** is `~/.ssh/zab-deployer` below: a plain `ssh-ed25519` key file with a passphrase, made for zab alone. It serves all four roles: SSH to the server, tag signing, break-glass access to the VMs and backup decryption (ADMIN §1.6, §1.7). It must be dedicated, never a personal key that also reaches other systems, such as your university's (§2.1). The file name is yours to choose: `zab-deployer` is this runbook's default, and an existing deployment may use another, as ADMIN's examples do. If yours has another name, use it wherever this runbook names `zab-deployer`.

## 1. Prerequisites on the laptop

1. **Tools.** `git` 2.34 or newer (SSH signing), bash 4.4 or newer (`deploy.sh` refuses older; macOS: `brew install bash`, with Homebrew's `bin` ahead of `/bin` in `PATH`), `python3` 3.12 or newer, the package's own floor (for `render_policy.py`, and `deploy.sh`'s `--wheel` check and `uv.lock` summary; where your system's is older, such as Debian 12's 3.11 or macOS's own 3.9, put a newer one first in `PATH`, such as Homebrew's), `uv`, the AWS CLI (v2, or v1 1.46 or newer: every option used here is in botocore 1.43.62), `ssh-keygen` and `age`:

   ```sh
   git --version; bash --version | head -1; uv --version; aws --version; age --version; python3 --version
   ```

   `deploy.sh --wheel` notes when your `uv` is not 0.13.7, the version with which the build's hash checks were last verified (ADMIN §9, V9). The note is for information and stops nothing: uv 0.12.22 built a release's wheel byte for byte as 0.11.24, the version checked before, did (DECISIONS, verification log). `uv self update 0.13.7` pins it if you want the checked version (standalone installs). Install `age` with `brew install age` or `apt install age`.
2. **The zab clone and a worktree of `main`,** for the checks before §9 makes the release's own worktree. `ZAB_REPO` is the repository you deploy from: the public zab repository, whose address `README.md`'s install line gives, or a fork or mirror whose releases you tag yourself. §9 says how their tags differ:

   ```sh
   ZAB_REPO=<the zab repository's clone URL>
   [ -d ~/zab ] || git clone "$ZAB_REPO" ~/zab
   git -C ~/zab fetch origin --tags
   git -C ~/zab worktree add --detach ~/zab-main origin/main
   ```
3. **The admin directory,** `~/zab-admin`: your copies of the server's configuration (`etc/`), its secrets (`secrets/`) and the role's policies (`policies/`). They are yours alone, so keep git from ever adding them:

   ```sh
   install -d -m 0700 ~/zab-admin ~/zab-admin/etc ~/zab-admin/etc/break-glass ~/zab-admin/secrets \
     ~/zab-admin/secrets/bots ~/zab-admin/policies
   if [ -e ~/zab-admin/.git ]; then
     (cd ~/zab-admin && printf '/etc/\n/secrets/\n/policies/\n' >> "$(git rev-parse --git-path info/exclude)")
   fi
   ```
4. **The AWS profile** reaches the account. If you use IAM Identity Center, `aws sso login --profile "$P"` first, so that no long-lived key sits on the laptop:

   ```sh
   aws sts get-caller-identity --profile "$P" --query Account --output text   # prints <acct>
   ```

## 2. SSH tag signing

### 2.1 The key

zab uses one key of its own for all four roles: `~/.ssh/zab-deployer`, a plain `ssh-ed25519` key file with a passphrase, comment `zab-deployer`. **Never a personal key,** one that also reaches other systems (your university's, GitHub, other servers):
- the scripts zab runs use the key through the agent, so they could use it wherever it reaches;
- a doubt about the key, from zab's side or another system's, would mean replacing it everywhere it reaches, and rotating the participant bot keys that the backups encrypted to it hold (ADMIN §1.7).

Make it once, and set a passphrase when asked. The first line asks twice, so run it alone, then the second:

```sh
[ -e ~/.ssh/zab-deployer ] || ssh-keygen -t ed25519 -C zab-deployer -f ~/.ssh/zab-deployer
ssh-keygen -l -f ~/.ssh/zab-deployer.pub    # 256 SHA256:… zab-deployer (ED25519)
```

It must be a plain key file: `age` decrypts the backups with the file, so a FIDO key (`ED25519-SK`) or a key only an agent holds can't serve (ADMIN §1.7). Keep its passphrase in your password manager.

**The agent.** Run zab work in a terminal with an agent of its own, which holds the dedicated key and nothing else. Every process run from that shell can use the agent, `deploy.sh`, `join_server.py` and whatever they start included. So never use a session agent (your desktop's, the macOS keychain's, a password manager's) that also holds personal keys, and use this terminal for zab alone. The first line asks for the passphrase: run it alone, then the second:

```sh
eval "$(ssh-agent -s)"; ssh-add -t 8h ~/.ssh/zab-deployer   # asks for the passphrase; forgets it after 8 hours
ssh-add -l                                                  # one line: 256 SHA256:… zab-deployer (ED25519)
```

ssh, `deploy.sh`, `join_server.py` and git's signing then use the key without asking. `age` reads the file, and asks for the passphrase itself (§8.2). In a new terminal, run both lines again; after 8 hours, run the `ssh-add` again. The agent outlives its terminal, so `eval "$(ssh-agent -k)"` stops it when you are done.

This limits which keys zab's commands are handed. It is no boundary against code that runs as you, which can reach any agent socket of yours.

**If you began with another key,** such as a personal one, redo with the dedicated key whatever you did with the old one:
- §2.2 and §2.3;
- §3.6's `~/.ssh/config` entry, then §3.8 for a server already launched;
- `admin_keys` in an `admin.toml` already written from §7.2;
- §8.2 and §8.3.

VMs launched with the old key in `admin_keys` keep it, spares included: `join_server.py` adds the dedicated key to the roster's VMs and removes the old one, over SSH, and the spares are torn down and launched again (§17, step 5, has the commands for both). Otherwise backups stay encrypted to the old key, and new VMs get it. A tag signed with the old key fails §11's check against the new `allowed_signers`: if you haven't pushed it, delete it and sign again (§13.1); if you have, make the next release instead. Then check, on a machine that holds the old key's `.pub`:

```sh
OLD=<old.pub>                                          # the old key's public half
grep -rlF -e "$(cut -d' ' -f2 "$OLD")" ~/zab-admin/etc  # prints nothing
ls ~/zab-admin/etc/break-glass                         # zab-deployer.pub
grep -h admin_keys ~/zab-admin/etc/admin.toml          # admin_keys = ["/etc/zab-admin/break-glass/zab-deployer.pub"]
git -C ~/zab config user.signingkey                    # …/.ssh/zab-deployer
```

The first grep looks for the old key's base64, which is all that `allowed_signers` and `backup_recipients` hold of it (no comment). The next two lines find it by file name: in `break-glass/` it may be under any name, and `admin_keys` names that file. The checks leave `~/.ssh/config` out, which may name the old key for other hosts: §3.6's `ssh -G` check covers zab's entry.

### 2.2 `allowed_signers`, as `deploy.sh` checks it

`deploy.sh` verifies every tag, on the laptop and again on the server, with `git verify-tag` against this file, and requires `Good "git" signature` (ADMIN §1.6). One line per signer, in the `git` namespace:

```sh
EMAIL=<email>
printf '%s namespaces="git" %s\n' "$EMAIL" "$(cut -d' ' -f1,2 ~/.ssh/zab-deployer.pub)" > ~/zab-admin/etc/allowed_signers
cat ~/zab-admin/etc/allowed_signers        # <email> namespaces="git" ssh-ed25519 AAAA…
```

It replaces the file: a line made earlier for another key goes.

### 2.3 git

In `~/zab` (its worktrees share the setting):

```sh
git -C ~/zab config gpg.format ssh
git -C ~/zab config user.signingkey "$HOME/.ssh/zab-deployer"
git -C ~/zab config gpg.ssh.allowedSignersFile "$HOME/zab-admin/etc/allowed_signers"
git -C ~/zab tag -s zab-signing-test -m test HEAD && git -C ~/zab tag -v zab-signing-test
git -C ~/zab tag -d zab-signing-test       # never pushed
```

`tag -v` prints `Good "git" signature for <email> with ED25519 key SHA256:…`. The signing of the release itself is §9.

### 2.4 Optional: a tag ruleset

Only for a repository whose releases you tag yourself (§9), on GitHub (ADMIN §1.6). The repository's *Settings → Rules → Rulesets → New tag ruleset*: target `v*`, exclude `v*rc*` (release candidates are tagged by whoever tests them), with *Restrict creations*, *Restrict updates* and *Restrict deletions*, and only the signers on the bypass list. It keeps final tags the signers' on GitHub. The deploy gate doesn't rely on it: the server checks the signature itself.

## 3. AWS: the server, in `$RS`

The harness makes the same resources for the test server (`aws_rig.py`), with `zab-role=test` added and a role named `zab-test-admin`. The server carries no `zab-role` tag, and never a `workshop=` or `zab-scope=` tag (ADMIN §1.1).

Cost: about $18 a month at list prices (a `t4g.small`, 30 GiB of gp3, the Elastic IP's public IPv4).

**A server already launched with another key pair:** don't launch another. Do §3.6's `~/.ssh/config` entry, then §3.8, which moves the server to the dedicated key.

```sh
NAME=<name>                 # zab-admin=<name>; e.g. prod
KEYPAIR=<key-pair>          # e.g. zab-deployer
MYCIDR="$(curl -fsS https://checkip.amazonaws.com)/32"   # this laptop's address; never an agent machine's (§3.1)
[[ $MYCIDR =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]] || echo "not one address: $MYCIDR"
```

If the check prints `not one address`, checkip's answer was malformed: set `MYCIDR` again before §3.1.

### 3.1 The security group `zab-admin`

443 and 80 from anywhere, for Caddy (TLS, the ACME challenge and the redirect); 22 from your address only. Outbound stays open: Zulip, GitHub, the AWS API, SSH to the VMs.

```sh
VPC=$(aws ec2 describe-vpcs --profile "$P" --region "$RS" \
  --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 create-security-group --profile "$P" --region "$RS" --group-name zab-admin \
  --description "zab admin server: 443 and 80 from anywhere, 22 from the deployers" --vpc-id "$VPC" \
  --tag-specifications "ResourceType=security-group,Tags=[{Key=zab-admin,Value=$NAME},{Key=Name,Value=zab-admin}]" \
  --query GroupId --output text)
aws ec2 authorize-security-group-ingress --profile "$P" --region "$RS" --group-id "$SG" \
  --ip-permissions 'IpProtocol=tcp,FromPort=443,ToPort=443,IpRanges=[{CidrIp=0.0.0.0/0,Description=caddy}]' \
                   'IpProtocol=tcp,FromPort=80,ToPort=80,IpRanges=[{CidrIp=0.0.0.0/0,Description=acme}]' \
                   "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$MYCIDR,Description=deployer}]" \
  --query Return --output text                     # True
echo "$SG"
```

Each `authorize-security-group-ingress` and `revoke-security-group-ingress` in this runbook ends `--query Return --output text`, so it prints only `True`. By default, an authorize prints each new rule with the account ID (its `GroupOwnerId` and its ARN), and a revoke the rule it removed, with your old address. The refresh's read-back, below, shows the rules instead.

**Refresh the SSH rule** whenever your address may have changed, which can be every few hours. It needs no old value.

**In one command** (#674), `workshop/adminserver/ssh-rule.sh`, from a reviewed checkout: `~/zab-main` until you have signed a release, then the release you signed (§9). It does what the block below does, and checks the read-back itself. It also checks that this terminal's agent holds the dedicated key alone (§2.1), since the SSH step after it needs it.

**Its values,** saved in `~/.config/zab/ssh-rule.conf` so that later runs need none. A flag still overrides the saved value. With neither, the script stops and says what to give:

```sh
~/zab-main/workshop/adminserver/ssh-rule.sh --save-defaults --profile "$P" --region "$RS" --key ~/.ssh/zab-deployer
# saved, in $HOME/.config/zab/ssh-rule.conf: profile <P>, region <RS>, key $HOME/.ssh/zab-deployer
```

**Home's address,** the script's `HOMEIP` (§0), kept in `~/.config/zab/homeip`. Record it on the network you share with an agent machine, while still on it. Record it again whenever home's address may have changed: the script warns when the record is over 30 days old.

```sh
~/zab-main/workshop/adminserver/ssh-rule.sh --record-home
# recorded: this network's address, as home, in $HOME/.config/zab/homeip (not printed)
# From here, run ssh-rule.sh from another network: a phone's hotspot, a VPN, your office.
```

**Then, from another network, before each SSH step,** a dry run if you like, which changes nothing, then the run:

```sh
~/zab-main/workshop/adminserver/ssh-rule.sh --dry-run
~/zab-main/workshop/adminserver/ssh-rule.sh
```

The run prints these lines. On the rules lines, the fields are separated by tabs; the last three, IPv6 ranges, source groups and prefix lists, are empty, so each such line ends with three tabs; and the rules come in any order:

```text
home: not this network ($HOME/.config/zab/homeip)
address: <your address>/32 (checkip)
key: SHA256:…, alone in the agent
group: sg-…, the admin server's group (profile <P>, region <RS>)
revoke sgr-…: True
authorize tcp 22 from <your address>/32: True
rules (protocol, ports, then IPv4 ranges, IPv6 ranges, groups and prefix lists):
  tcp	80	80	0.0.0.0/0			
  tcp	22	22	<your address>/32			
  tcp	443	443	0.0.0.0/0			
ok: 443 and 80 from 0.0.0.0/0, 22 from <your address>/32 alone
```

There is one `revoke` line for each old rule for port 22, and none when there is none. The dry run prints `DRY RUN: nothing changes` first, then the same lines up to `group:`. Then come `would revoke sgr-…` and `would authorize tcp 22 from <your address>/32`, and the rules as they are now, the old 22 rules among them. It ends `ok: the run would leave 443 and 80 from 0.0.0.0/0, 22 from <your address>/32 alone`. These lines are from a run against a test group (#743).

- **No home address.** The script refuses to start without one. Pass `--home-unknown` instead when you share no network with an agent machine, or are away with none recorded; or write `none` into the file. Either prints a `warning:` line in place of the `home:` line.
- **The key.** When the agent lacks it, the script prints the commands that load it, since a script can't start an agent for the shell that runs it. Paste them, then run the script again: the `ssh-add` line asks for the passphrase.
- **A `stopped: …` line** says what to fix:
  - **Before the revokes** (the address, home, the key, the group, a rule ID): nothing changed.
  - **A revoke or the authorize that fails after a revoke:** the old rules may be gone and the new one not there, so port 22 may admit nothing. The line says so: `stopped: port 22 may admit nothing now: run this again, or BOOTSTRAP §3.1's block`. Run the script again: it finds no old rule, and admits your address. If AWS refuses again, its error is on the line above: fix that, or use the block below.
  - **After the read-back:** another rule reaches the group. See below.
- `--close` revokes every rule for port 22, from any network, and ends `ok: 443 and 80 from 0.0.0.0/0`; `--help` lists the options.
- `--group-name NAME` looks the group up by another name than `zab-admin`, still with the `zab-admin` tag, such as a test server's.

**By hand,** the fallback, in one block. On your laptop, it:
1. finds the server's group by its name and its `zab-admin` tag, so it never picks another group of that name in another VPC;
2. checks that the lookup gave one group ID (`sg-…`), and that checkip's answer is one address and not `$HOMEIP` (§0), and touches nothing otherwise;
3. revokes every rule for port 22 alone (22 to 22), whatever its source: an IPv4 or IPv6 range, a source group or a prefix list. Then it admits your current address alone;
4. reads the group's rules back.

```sh
SG=$(aws ec2 describe-security-groups --profile "$P" --region "$RS" \
  --filters Name=group-name,Values=zab-admin Name=tag-key,Values=zab-admin \
  --query 'SecurityGroups[0].GroupId' --output text)
NEW="$(curl -fsS https://checkip.amazonaws.com)/32"
if ! [[ ${HOMEIP:-} == none || ${HOMEIP:-} =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  echo "stopped: set HOMEIP first (§0)"
elif [[ $NEW == "$HOMEIP" ]]; then
  echo "stopped: $NEW is HOMEIP, a network an agent machine shares: use another network"
elif [[ $SG =~ ^sg-[0-9a-f]+$ && $NEW =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  for R in $(aws ec2 describe-security-group-rules --profile "$P" --region "$RS" \
      --filters "Name=group-id,Values=$SG" \
      --query 'SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId' --output text); do
    aws ec2 revoke-security-group-ingress --profile "$P" --region "$RS" --group-id "$SG" \
      --security-group-rule-ids "$R" --query Return --output text
  done
  aws ec2 authorize-security-group-ingress --profile "$P" --region "$RS" --group-id "$SG" \
    --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$NEW,Description=deployer}]" \
    --query Return --output text
else
  echo "stopped: group '$SG', address '$NEW'"
fi
aws ec2 describe-security-groups --profile "$P" --region "$RS" --group-ids "$SG" \
  --query 'SecurityGroups[0].IpPermissions[].[IpProtocol,FromPort,ToPort,join(`","`,IpRanges[].CidrIp || `[]`),join(`","`,Ipv6Ranges[].CidrIpv6 || `[]`),join(`","`,UserIdGroupPairs[].GroupId || `[]`),join(`","`,PrefixListIds[].PrefixListId || `[]`)]' --output text
```

The read-back prints one line per rule: protocol, ports, then its sources: IPv4 ranges, IPv6 ranges, source security groups and prefix lists. It must print exactly three rules:
- 443 from `0.0.0.0/0`;
- 80 from `0.0.0.0/0`;
- 22 from your `/32` alone.

The last three columns must be empty on every line. Any of these means someone changed the group:
- a fourth rule;
- an IPv6 range;
- a source group or prefix list, which can share the 22 rule and admit other hosts;
- `-1` (all traffic), or ports that cover 22.

Remove it before you connect. The refresh never revokes the last kind: it revokes only rules for port 22 alone, so that it never takes one that also carries 80 or 443. The script checks these lines itself, and stops if any other rule is there.

SSH is needed only to deploy, so run it right before:
- §3.6's first connection, or §3.8's;
- every deploy: §11's bootstrap and wheel, and later upgrades;
- §12's checks on the server, and any other SSH step later, such as §6.5's or §13.1's.

**Why no agent machine.** A coding agent runs code it writes or fetches, and a prompt injection in a file, a web page or a message can steer it. So treat any machine where coding agents run as compromised: it holds no credential of this deployment, and has no network path to the server, whose SSH admits your address alone (ADMIN §1.4).

**A network you share with an agent machine.** Machines on one network, such as your home's, reach the internet from one public IPv4, so checkip prints the same address on each. If a machine where coding agents run shares a network with you, a rule for your address there admits it too (§13.2), which is why the refresh refuses `$HOMEIP` (§0). Then run the refresh, and every SSH step after it, from another network: a phone's hotspot, a VPN, your office. The other AWS steps and the Zulip UI can stay there. A rule made from that network names the agent machine's address: refresh it from the other network before you connect.

### 3.2 The role and instance profile `zab-admin`

The role is made now, empty. Its managed policies come in §10, rendered on the laptop from your `admin.toml` by the signed release (`workshop/adminserver/README.md`, "The instance role's policies"). IAM evaluates a role's policies at each call, so the instance can run before they are attached. If `create-role` answers `EntityAlreadyExists`, stop: something else uses that name in the account. Each create prints only the name: by default it prints the new resource, whose ARN holds the account ID.

```sh
aws iam create-role --profile "$P" --role-name zab-admin \
  --assume-role-policy-document "file://$HOME/zab-main/workshop/waker/trust-ec2.json" \
  --description "zab admin server, docs/ADMIN.md section 5" \
  --query Role.RoleName --output text                                   # zab-admin
aws iam create-instance-profile --profile "$P" --instance-profile-name zab-admin \
  --query InstanceProfile.InstanceProfileName --output text             # zab-admin
aws iam add-role-to-instance-profile --profile "$P" --instance-profile-name zab-admin --role-name zab-admin
```

### 3.3 Your key pair in `$RS`

```sh
aws ec2 describe-key-pairs --profile "$P" --region "$RS" --key-names "$KEYPAIR" \
  --query 'KeyPairs[0].KeyFingerprint' --output text ||
aws ec2 import-key-pair --profile "$P" --region "$RS" --key-name "$KEYPAIR" \
  --public-key-material "fileb://$HOME/.ssh/zab-deployer.pub"
```

### 3.4 The instance

A `t4g.small` on stock Ubuntu 24.04 arm64, never the workshop AMI (ADMIN §1.1). The image comes from Canonical's public parameter; check its name and root device before the launch:

```sh
AMI=$(aws ssm get-parameter --profile "$P" --region "$RS" \
  --name /aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
  --query Parameter.Value --output text)
aws ec2 describe-images --profile "$P" --region "$RS" --image-ids "$AMI" \
  --query 'Images[0].[Name,Architecture,RootDeviceName]' --output text
# ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-…   arm64   /dev/sda1
ROOTDEV=$(aws ec2 describe-images --profile "$P" --region "$RS" --image-ids "$AMI" \
  --query 'Images[0].RootDeviceName' --output text)
```

Then launch it: 30 GiB encrypted gp3, IMDSv2 with a hop limit of 1, termination protection, the instance profile, your key pair, and the server's tag on the instance and its volume. The volume mapping names the image's own root device (`$ROOTDEV`), as the harness does (`aws_rig.launch_server`): under any other name, EC2 would add a second volume and boot from the image's default 8 GiB root. A refusal naming the instance profile (`Invalid IAM Instance Profile name`) means IAM hasn't propagated it yet: wait 20 s and run the same command again.

```sh
I=$(aws ec2 run-instances --profile "$P" --region "$RS" \
  --image-id "$AMI" --instance-type t4g.small --count 1 \
  --key-name "$KEYPAIR" --security-group-ids "$SG" \
  --iam-instance-profile Name=zab-admin --disable-api-termination \
  --metadata-options HttpTokens=required,HttpPutResponseHopLimit=1,HttpEndpoint=enabled \
  --block-device-mappings "DeviceName=$ROOTDEV,Ebs={VolumeSize=30,VolumeType=gp3,Encrypted=true,DeleteOnTermination=true}" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=zab-admin,Value=$NAME},{Key=Name,Value=zab-admin}]" \
                       "ResourceType=volume,Tags=[{Key=zab-admin,Value=$NAME},{Key=Name,Value=zab-admin}]" \
  --query 'Instances[0].InstanceId' --output text)
aws ec2 wait instance-running --profile "$P" --region "$RS" --instance-ids "$I"
aws ec2 describe-instances --profile "$P" --region "$RS" --instance-ids "$I" \
  --query 'Reservations[0].Instances[0].[InstanceType,MetadataOptions.HttpTokens,MetadataOptions.HttpPutResponseHopLimit,ends_with(IamInstanceProfile.Arn || `""`, `":instance-profile/zab-admin"`)]' --output text
aws ec2 describe-instance-attribute --profile "$P" --region "$RS" --instance-id "$I" \
  --attribute disableApiTermination --query DisableApiTermination.Value
# t4g.small  required  1  True   and   true
aws ec2 describe-volumes --profile "$P" --region "$RS" --filters "Name=attachment.instance-id,Values=$I" \
  --query 'Volumes[].[Attachments[0].Device,Size,VolumeType,Encrypted]' --output text
# exactly one line: /dev/sda1  30  gp3  True
```

The first line's `True` says the instance has the profile `zab-admin`: it checks the end of the profile's ARN, which holds the account ID, without printing it. `False` means another profile, or none.

Anything else from `describe-volumes` (two lines, `8`, `False`) means the root volume isn't the one ADMIN §1.1 asks for. Terminate the instance with §13.1's first three commands (the protection lifted, the terminate, the wait), then launch again.

### 3.5 The Elastic IP

```sh
ALLOC=$(aws ec2 allocate-address --profile "$P" --region "$RS" --domain vpc \
  --tag-specifications "ResourceType=elastic-ip,Tags=[{Key=zab-admin,Value=$NAME},{Key=Name,Value=zab-admin}]" \
  --query AllocationId --output text)
aws ec2 associate-address --profile "$P" --region "$RS" --instance-id "$I" --allocation-id "$ALLOC"
EIP=$(aws ec2 describe-addresses --profile "$P" --region "$RS" --allocation-ids "$ALLOC" \
  --query 'Addresses[0].PublicIp' --output text)
echo "$EIP"
```

### 3.6 SSH, with the host key pinned

The harness pins the server's host key from the fingerprints cloud-init prints on the console at the first boot, never on first use (`aws_rig.pin_host_key`). Do the same. The console may take a few minutes to show them:

```sh
aws ec2 get-console-output --profile "$P" --region "$RS" --instance-id "$I" --latest --output text |
  sed -n '/BEGIN SSH HOST KEY FINGERPRINTS/,/END SSH HOST KEY FINGERPRINTS/p'
```

Add this entry to `~/.ssh/config`, with `$HOST`'s and `$EIP`'s values. No agent or X11 forwarding, ever. `IdentityAgent SSH_AUTH_SOCK` keeps ssh on §2.1's agent when a later block names another, such as a password manager's.

**Put it above any `Host *` block.** ssh takes the *first* value it finds for each option, so an earlier `Host *` with `ForwardAgent yes`, `IdentityAgent …` or `StrictHostKeyChecking accept-new` would override this entry without a word. `deploy.sh` passes none of these options itself.

```text
Host <the server's name, $HOST>
  HostName <the Elastic IP>
  User ubuntu
  IdentityFile ~/.ssh/zab-deployer
  IdentitiesOnly yes
  IdentityAgent SSH_AUTH_SOCK
  ForwardAgent no
  ForwardX11 no
  ClearAllForwardings yes
  StrictHostKeyChecking yes
  GlobalKnownHostsFile /dev/null
```

Check what ssh will actually use:

```sh
ssh -G "$HOST" | grep -i -E '^(hostname|user|identityfile|identityagent|forwardagent|forwardx11|stricthostkeychecking|globalknownhostsfile|userknownhostsfile|knownhostscommand) '
# user ubuntu, hostname <the Elastic IP>, forwardx11 no, stricthostkeychecking true,
# identityagent SSH_AUTH_SOCK, identityfile ~/.ssh/zab-deployer, globalknownhostsfile /dev/null,
# userknownhostsfile /…/.ssh/known_hosts /…/.ssh/known_hosts2, forwardagent no (one line each)
```

Any other `forwardagent`, `identityagent` or `stricthostkeychecking` means a block above this one wins: move this entry up. A second `identityfile` line comes from such a block too (`IdentityFile` adds up). `GlobalKnownHostsFile /dev/null` leaves out the machine's own list, `/etc/ssh/ssh_known_hosts`, from which ssh would take a host key too; an entry made before that line was here lacks it: add it. With the line there, another `globalknownhostsfile` means a block above wins, as for the first three. Another `userknownhostsfile`, or a `knownhostscommand` line, comes from another block, yours or the machine's (`/etc/ssh/ssh_config`), above or below: ssh then trusts the keys which that one gives for the server.

**A server launched with another key pair** refuses the dedicated key: its first connection is §3.8's. Otherwise, refresh the SSH rule (§3.1), and connect once, with `-o StrictHostKeyChecking=ask` (the command line comes before the file, so ssh asks this one time, on a line of its own). Accept the key only if the `ED25519` fingerprint ssh shows is the one the console printed:

```sh
ssh -o StrictHostKeyChecking=ask "$HOST" 'lsb_release -ds; uname -m; sudo -n true && echo sudo ok'
# Ubuntu 24.04… LTS   aarch64   sudo ok
```

From then on, `StrictHostKeyChecking yes` refuses any other host key. `deploy.sh --host "$HOST"` uses this entry. EC2 Instance Connect (§3.8) stops working once the bootstrap installs the IMDS rule, as intended (the adminserver README, "IMDS").

### 3.7 Finding the IDs again

```sh
NAME=<name>
SG=$(aws ec2 describe-security-groups --profile "$P" --region "$RS" \
  --filters Name=group-name,Values=zab-admin Name=tag-key,Values=zab-admin \
  --query 'SecurityGroups[0].GroupId' --output text)
I=$(aws ec2 describe-instances --profile "$P" --region "$RS" \
  --filters "Name=tag:zab-admin,Values=$NAME" Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query 'Reservations[0].Instances[0].InstanceId' --output text)
ALLOC=$(aws ec2 describe-addresses --profile "$P" --region "$RS" \
  --filters "Name=tag:zab-admin,Values=$NAME" --query 'Addresses[0].AllocationId' --output text)
EIP=$(aws ec2 describe-addresses --profile "$P" --region "$RS" --allocation-ids "$ALLOC" \
  --query 'Addresses[0].PublicIp' --output text)
```

### 3.8 A server launched with another key

For a server launched with a key pair other than the dedicated key's. This puts the dedicated key alone in `~ubuntu/.ssh/authorized_keys`, without ever using the old key. EC2 Instance Connect pushes the dedicated key's public half to the instance, which admits it for 60 s. That works only until the bootstrap installs the IMDS rule (§3.6), so do this before §11. The instance's key pair can stay: cloud-init writes its key at the first boot only.

1. **Ready:**
   - §2.1's terminal, its agent holding the dedicated key;
   - §3.6's `~/.ssh/config` entry, with `IdentityFile ~/.ssh/zab-deployer`, and its `ssh -G` check;
   - `$I` (§3.7);
   - the SSH rule refreshed from where you are (§3.1).
2. **The host key's fingerprint,** to check this machine's first connection against. On the machine where you pinned it in §3.6, this prints it. Otherwise use the console's, from §3.6's command, if it still shows the first boot:

   ```sh
   ssh-keygen -l -F <the Elastic IP>    # or "$EIP" where §3.7 set it; … ED25519 SHA256:…
   ```
3. **Push the key, then connect within 60 s.** The connection replaces `authorized_keys` with the dedicated key alone, and prints the file back. Accept the host key only if its `ED25519` fingerprint is step 2's. The `ssh` asks for it, so paste the two commands one at a time:

   ```sh
   aws ec2-instance-connect send-ssh-public-key --profile "$P" --region "$RS" --instance-id "$I" \
     --instance-os-user ubuntu --ssh-public-key "file://$HOME/.ssh/zab-deployer.pub" --query Success --output text
   # True
   ssh -o StrictHostKeyChecking=ask "$HOST" \
     'umask 077 && cat > ~/.ssh/ak.new && test -s ~/.ssh/ak.new && mv ~/.ssh/ak.new ~/.ssh/authorized_keys && cat ~/.ssh/authorized_keys' \
     < ~/.ssh/zab-deployer.pub
   # ssh-ed25519 AAAA… zab-deployer
   ```

   `Permission denied (publickey)` means the push expired first, such as while you compared the fingerprint: run both commands again. A host key you accepted isn't asked again.
4. **A minute later,** once the push has expired, check with the dedicated key by itself:

   ```sh
   ssh "$HOST" 'cat ~/.ssh/authorized_keys; sudo -n true && echo sudo ok'
   # ssh-ed25519 AAAA… zab-deployer, then sudo ok
   ```

   Getting in now proves that the file admits the key, since the push no longer does. If it refuses, push again and fix the file over that connection: until §11, EC2 Instance Connect is the way back in.

### 3.9 Swap: a 2 GB file

**The server keeps a 2 GB swap file** (#717). A `t4g.small` has 2 GiB and no swap, and the bot and the collector have no memory cap of their own, so a spike, such as a deploy's build beside the running units, then slows the server instead of having the kernel kill one of them. It is not for the waker's start-up, which since #717 peaks at up to about 270 MB, measured, under its unit's `MemoryMax=512M` (ADMIN §1.2). Make it once, before §11; the `/etc/fstab` line keeps it across reboots:

```sh
ssh "$HOST" 'sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile && echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab'
# Setting up swapspace version 1, size = 2 GiB (2147479552 bytes), a UUID line, then: /swapfile none swap sw 0 0
ssh "$HOST" 'swapon --show=NAME,SIZE --noheadings; grep -c "^/swapfile[[:space:]]" /etc/fstab'
# /swapfile   2G, then: 1
```

**A server that has a swap file already,** made by hand before this step was written (ADMIN §1.8): the second command alone. If `grep` prints `0`, the file is not in `/etc/fstab`, and the next reboot drops it: add the line with `ssh "$HOST" 'echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab'`, then run the second command again.

## 4. DNS

In your domain's DNS, add:

| Name | Type | Value | TTL |
|---|---|---|---|
| `$HOST` | A | the Elastic IP (`$EIP`) | 300 |

No AAAA record: the server has no IPv6 address. If the zone has CAA records, they must allow `letsencrypt.org`, Caddy's CA. Check it before §11, since Caddy asks for its certificate when it first starts:

```sh
dig +short "$HOST" A                  # the Elastic IP
dig +short "${HOST#*.}" CAA           # nothing, or a line naming letsencrypt.org
```

## 5. Zulip, in the web UI

Everything here is an organization owner's action in the web UI. The harness does the same on a test organization through the API (`zulip_rig.py`).

### 5.1 `zab-provisioner`: one account, a Moderator

`zab-provisioner` is the human account whose key provisions participants: it owns their bots, binds them to their roster rows by e-mail, and creates new workshops' bots and channels (ADMIN §1.5, §5). **One account, ever:** a second would hold a second key with the provisioner's power, and `move_bots.py` pins its target by user ID and checks the full name, so two accounts of that name are an ambiguity it must never meet.

1. **The account.** If the organization has none yet, invite one (*Invite users*, role **Moderator**, an address you control that no other Zulip account uses), accept the invitation in a private window, and set its full name to exactly `zab-provisioner`. If it exists, find it under *Organization settings → Users*: its role must be **Moderator** (set it if it isn't), and its full name exactly `zab-provisioner`. A Moderator can read every address whose visibility includes moderators, which binding participants by e-mail needs, and can't change the organization's settings or anyone's role.
2. **Its user ID.** Note it from its profile; §5.6 prints it too.
3. **Its key.** Signed in as `zab-provisioner`: *Personal settings → Account & privacy → API key → Manage your API key → Download zuliprc*. Then, on the laptop, with the downloaded file's path:

   ```sh
   F=<the downloaded zuliprc>
   install -m 0600 "$F" ~/zab-admin/secrets/provisioner.zuliprc && rm "$F"
   ```

   Don't *Generate new API key* unless the old one leaked. §5.6 checks that the key is this account's, a `moderator`.
4. **Its password: keep it,** in your password manager. §13.3, for a server that may be compromised, signs in as `zab-provisioner` to regenerate its key and the admin bots' keys.

It owns every participant bot, so it is **never** subscribed to `#zab-admins` or to any `#…-organizers` channel (ADMIN §1.5). It **is** subscribed to each `#…-fleet-alerts` channel (§5.4).

### 5.2 The org's default e-mail visibility

*Organization settings → Default user settings*, under privacy: *Who can access user's email address* is **Admins, moderators and members** (API value 2; ORGANIZERS §1.1 item 7). Set it before any participant is invited: it is the default for accounts created afterwards. The provisioner, a Moderator, then binds new participants by e-mail, and so do their own bots, which are members. The trade-off: members can see each other's addresses (SPEC §5.2).

### 5.3 The admin bots

**Create them signed in as `zab-provisioner`** (a private window, with its password: §5.1). Each bot then starts out owned by it, the owner ADMIN §1.7's recovery assumes, with no owner change to make. It also checks early that a Moderator may create a generic bot, as `!new-workshop` will with the provisioner's key (ADMIN §9, V11).

Create each one under *Personal settings → Bots → Add a new bot*, as a **Generic bot**, with exactly these names: commands may mention a bot by its full name, and the bots' hints name each other by it (ADMIN §2.1).

| Full name | Bot e-mail (short name) | Serves | Its key, saved as |
|---|---|---|---|
| `Workshop admin` | `workshop-admin` | the server-level verbs, `!new-workshop` among them, in `#zab-admins` | `~/zab-admin/secrets/global.zuliprc` |
| `Workshop admin · <WS>` | `<WS>-admin` | the first workshop, in `#<WS>-organizers` | `~/zab-admin/secrets/bots/<WS>.zuliprc` |

These two only. The `·` is U+00B7, a middle dot (macOS: Option-Shift-9). For each bot, *Download zuliprc* from its row in *Personal settings → Bots*, and move the file at once to the path in the table (each download is named `zuliprc`):

```sh
F=<the downloaded zuliprc>; install -m 0600 "$F" ~/zab-admin/secrets/global.zuliprc && rm "$F"
F=<the next download>; install -m 0600 "$F" ~/zab-admin/secrets/bots/"$WS".zuliprc && rm "$F"
```

Then sign out of `zab-provisioner`'s window: §5.4 is done from your own account.

- **If Zulip doesn't let the provisioner add a bot,** the organization's bot-creation setting leaves Moderators out, and `!new-workshop` would fail the same way: let Moderators add bots, in *Organization settings → Organization permissions*, then add the bot again.
- **A bot you made as yourself** works as well once `zab-provisioner` owns it: *Organization settings → Bots*, edit the bot, *Owner*, as an organization administrator or organization owner: Zulip Cloud lets no one else change a bot's owner, not even the bot's owner (#758). The move changes no key (ADMIN §9, V15).

§5.6 prints each bot's owner.

**No bot for a later workshop.** `!new-workshop` creates each new workshop's bot itself, `Workshop admin · <name>`, with the provisioner's key (ADMIN §2.9). One made by hand under that name would leave `!new-workshop` the name taken.

### 5.4 The channels

Create each one **from your own account, never as `zab-provisioner`:** a channel's creator is subscribed to it, and becomes its administrator by default. Use *Channel settings → Create channel* (the gear menu). Each is **private with shared history**, which Zulip's form doesn't name as such:
- *Who can access this channel*: **Private**;
- *Subscribers can view messages sent before they joined*: ticked, which is shared history.

After the creation, both settings are in the channel's *Permissions* tab, and §5.6 prints them. Give each exactly these subscribers. Each bot warns, at its start and hourly, about any other subscriber of its own channel (ADMIN §2.1); it never changes them.

| Channel | Subscribers | Never |
|---|---|---|
| `#zab-admins` | the global admins, `Workshop admin` | `zab-provisioner`, any other bot |
| `#<WS>-organizers` | the global admins, the workshop's organizers, `Workshop admin · <WS>` | `zab-provisioner`, helpers, participants |
| `#<WS>-fleet-alerts` | the global admins, the workshop's organizers, `zab-provisioner` | |

- **These three only.** `!new-workshop` creates a later workshop's channels, `#<name>-organizers` and `#<name>-fleet-alerts`, with their members (ADMIN §2.9). So don't create one by hand: `!new-workshop` would find the name taken.
- **The first workshop's participants' channel, optional** (#627). Its subscribers become the workshop's roster (ORGANIZERS §3.1): a private channel with shared history, with the workshop's organizers and `zab-provisioner`, into which the organizers invite the participants by e-mail. Its ID goes into `channel` (§7.2). Without one, delete that line: the organizers then import the roster as a CSV. A later workshop's is `!new-workshop`'s `channel=` (ADMIN §2.9).
- **The alerts channel** takes no commands. The waker posts a failed wake there through the participant's own bot, which may post in a private channel only if it or its owner is subscribed: hence `zab-provisioner`.
- **A channel of one of these names that exists already** may be reused only if its subscribers are exactly those of the table.

### 5.5 The global admins' user IDs

Yours: click your name, then *View profile*: the profile shows the *User ID*. Each other global admin's (§0), and each of the first workshop's organizers', the same way, on their profiles. §5.6 prints them anyway, from the channels' member lists: check them there.

### 5.6 Read the IDs back from the keys

This reads, with each key you saved, its own identity and channels, and prints no key. It checks the keys work, and gives every ID `admin.toml` needs:

```sh
cd ~/zab-admin/secrets && python3 -I - global.zuliprc bots/*.zuliprc provisioner.zuliprc <<'EOF'
import base64, configparser, json, sys, urllib.request
ROLES = {100: "owner", 200: "administrator", 300: "moderator", 400: "member", 600: "guest"}
names = {}
def api(rc, path):
    config = configparser.ConfigParser(interpolation=None)
    try:  # never shows the error: it may quote a line, and a line may be the key
        found = config.read(rc)
    except (configparser.Error, UnicodeDecodeError):
        sys.exit("%s: not a zuliprc (it doesn't parse)" % rc)
    if not found or not config.has_section("api"):
        sys.exit("%s: missing, or not a zuliprc (no [api] section)" % rc)
    a = config["api"]
    if not all(a.get(field) for field in ("site", "email", "key")):
        sys.exit("%s: its [api] section lacks site, email or key" % rc)
    request = urllib.request.Request(a["site"].rstrip("/") + "/api/v1/" + path)
    pair = (a["email"] + ":" + a["key"]).encode()
    request.add_header("Authorization", "Basic " + base64.b64encode(pair).decode())
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)
def who(rc, uid):
    if uid not in names:
        names[uid] = api(rc, "users/%d" % uid)["user"]["full_name"]
    return "%d %s" % (uid, names[uid])
for rc in sys.argv[1:]:
    me = api(rc, "users/me")
    kind = "bot" if me["is_bot"] else ROLES.get(me.get("role"), "role %s" % me.get("role"))
    if me["is_bot"]:
        kind += ", owner " + (who(rc, me["bot_owner_id"]) if me.get("bot_owner_id") else "none")
    print('%s: user %d "%s" <%s>, %s' % (rc, me["user_id"], me["full_name"], me["email"], kind))
    for s in api(rc, "users/me/subscriptions")["subscriptions"]:
        line = "  #%s: channel %d" % (s["name"], s["stream_id"])
        if s["invite_only"]:
            shared = "shared" if s.get("history_public_to_subscribers") else "protected"
            members = api(rc, "streams/%d/members" % s["stream_id"])["subscribers"]
            line += ", private, %s history, members: " % shared
            line += ", ".join(who(rc, u) for u in sorted(members))
        else:
            line += ", web-public" if s.get("is_web_public") else ", public"
        print(line)
EOF
```

A file that is missing, or isn't a zuliprc, stops it with one line naming the file and never quoting it, such as `global.zuliprc: missing, or not a zuliprc (no [api] section)` or `…: not a zuliprc (it doesn't parse)`. Put the right zuliprc at the path §5.1 or §5.3's table gives, downloaded again if need be, then run it again.

Check what it prints, for three keys: `global.zuliprc`, `bots/<WS>.zuliprc` (the only file under `bots/`) and `provisioner.zuliprc`:
- each of the two bots is a `bot, owner <id> zab-provisioner`, with the full name of §5.3, subscribed to its own private channel of §5.4 and to no other private channel (public default channels, if Zulip added any, don't matter);
- `provisioner.zuliprc` is `"zab-provisioner"`, a `moderator`, in `#<WS>-fleet-alerts` (and in the participants' channel, if there is one) and in no `#…-organizers` or `#zab-admins`;
- each of §5.4's channels is `private, shared history`, and its member list is the table's.

What to fix:
- **A §5.4 channel whose line says `public`,** with no members after it, was created public. In its *Permissions* tab, set *Who can access this channel* to **Private** and tick *Subscribers can view messages sent before they joined*. Anyone in the org could join it while it was public, so remove from its *Subscribers* tab everyone the table doesn't name, then run this again.
- **`protected history`:** tick that box in the channel's *Permissions* tab.
- **A bot's `owner`** other than `zab-provisioner`: make it the owner (§5.3).

Note each bot's user ID and e-mail, each channel's ID, and the global admins' and organizers' user IDs, for §7.

### 5.7 The organization's settings for workshops

Once per organization, an owner checks these, besides §5.2's e-mail visibility. The bridge depends on the first three (SPEC §4.1); the participants' sandboxes and the repository invitations on the rest.

- *Organization permissions → Message editing:* editing allowed, with no time limit. The bridge edits its status messages throughout turns that can last hours.
- *Organization permissions → Moving messages:* members may edit topics and move messages, with no time limit, so that participants can reorganize their sessions.
- *Organization settings → Compose settings:* the *general chat* topic is not allowed. Topic = session.
- *Organization permissions → Channel permissions:* members may create public and private channels and subscribe others to channels: participants administer their sandboxes, may make them public, create channels and add collaborators and their own bots to them (`docs/quickstart.md`). **Web-public channels stay disabled,** so that the agents' output stays inside the organization. Wildcard mentions of many users: administrators and moderators only.
- *Organization permissions → Other permissions:* members may create bots, for a participant who goes on with zab on their own machine (`README.md`).
- *Organization settings → Custom profile fields:* a field named **GitHub**, of type *External account → GitHub*. Participants put their GitHub username there, and `provision_repos.py` invites that login to their repository. It is self-reported: it never binds a Zulip user to a roster row, which the e-mail does ([`workshop/admin/README.md`](../workshop/admin/README.md) §1, §1b).
- *Default user settings* (for users who join afterwards): follow the topics you start or take part in, with followed-topic notifications on, so that a participant hears when their agent answers.

## 6. AWS: each region, once

**Each region the workshops use is set up once,** by the account owner (ADMIN §5, "Setting up a region"): a security group and an AMI copy for the fleet's VMs, both tagged `zab-scope=$SCOPE` (§6.1). Nothing is made per workshop by hand: the server imports each workshop's key pair itself, at the bootstrap for the first workshop (`deploy.sh`'s `fleet_key`, §6.3) and through `!new-workshop` for the others.
- **At the bootstrap:** the first workshop's region, `$WR`, with §6.1; its IDs for `admin.toml` with §6.2.
- **A region added later,** for a later workshop: §6.5, which runs §6.1 there, adds the region to `admin.toml`'s `[global] regions` and the role's policy, and checks it with `!new-workshop`.
- **A new image** in a region already set up: only §6.1's copy and its tag, with the new image as the source; the group exists already. `!new-workshop` uses the region's newest image tagged `zab-scope=$SCOPE`, and shows it in its plan; an existing workshop keeps the image its entry names until a global admin moves it to the newest, in `#zab-admins`, with no SSH session: `!set-workshop <ws> ami=newest`, approved (ADMIN §2.10; NEW-WORKSHOP §6). Only VMs launched afterwards use it. Once no workshop needs the older image, remove its tag: `aws ec2 delete-tags --profile "$P" --region "$R" --resources <older-ami> --tags Key=zab-scope`.

### 6.1 The fleet's security group and image, per region

Run this section once per region, with `R` set to it. These are the fleet's, never the server's: the server's own group `zab-admin` (§3.1) never carries `zab-scope`.

**The security group `zab-fleet`,** SSH only: exactly TCP 22, from `0.0.0.0/0` and `::/0`, as `launch.py` requires (`validate_security_group`: no other inbound rule, and never the VPC's default group):

```sh
R=<region>                  # the region to set up: $WR at the bootstrap
VPCW=$(aws ec2 describe-vpcs --profile "$P" --region "$R" \
  --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SGW=$(aws ec2 create-security-group --profile "$P" --region "$R" --group-name zab-fleet \
  --description "zab workshop VMs: SSH only" --vpc-id "$VPCW" \
  --tag-specifications "ResourceType=security-group,Tags=[{Key=zab-scope,Value=$SCOPE},{Key=Name,Value=zab-fleet}]" \
  --query GroupId --output text)
aws ec2 authorize-security-group-ingress --profile "$P" --region "$R" --group-id "$SGW" \
  --ip-permissions 'IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=0.0.0.0/0}],Ipv6Ranges=[{CidrIpv6=::/0}]' \
  --query Return --output text                     # True
aws ec2 describe-security-groups --profile "$P" --region "$R" --group-ids "$SGW" \
  --query 'SecurityGroups[0].IpPermissions[].[IpProtocol,FromPort,ToPort,join(`","`,IpRanges[].CidrIp || `[]`),join(`","`,Ipv6Ranges[].CidrIpv6 || `[]`),join(`","`,UserIdGroupPairs[].GroupId || `[]`),join(`","`,PrefixListIds[].PrefixListId || `[]`)]' --output text
echo "$R $SGW"
```

The read-back has §3.1's columns: protocol, ports, IPv4 ranges, IPv6 ranges, source groups, prefix lists. It must print exactly one line, `tcp 22 22 0.0.0.0/0 ::/0`, with the last two columns empty.

**The image,** a dated copy of the workshop image, `zab-fleet-YYYYMMDD`, tagged with the scope at its creation, the image and its snapshots. Its name is the source's where that is a `zab-fleet-…` copy, so that one image has one name in every region, and otherwise the day of the copy. Its source is one of two, each with its own block:

- **Your first region, at the bootstrap:** the image you built ([`workshop/ami/README.md`](../workshop/ami/README.md)), which must be this account's. No region has a scoped image yet, so give its ID and region by hand:

  ```sh
  SRC_REGION=<the built image's region>; SRC=<its ami-…>
  aws ec2 describe-images --profile "$P" --region "$SRC_REGION" --image-ids "$SRC" \
    --query 'Images[0].[ImageId,Name,State]' --output text       # ami-…  <the name build_ami.py gave it>  available
  ```
- **A region set up already,** for every later region: its newest image tagged `zab-scope=$SCOPE`, as `!new-workshop` reads it:

  ```sh
  SRC_REGION=<a region set up already>
  SRC=$(aws ec2 describe-images --profile "$P" --region "$SRC_REGION" --owners self \
    --filters "Name=tag:zab-scope,Values=$SCOPE" Name=state,Values=available \
    --query 'sort_by(Images,&CreationDate)[-1].ImageId' --output text)
  aws ec2 describe-images --profile "$P" --region "$SRC_REGION" --image-ids "$SRC" \
    --query 'Images[0].[ImageId,Name,State]' --output text       # ami-…  zab-fleet-…  available
  ```

Either read-back prints one line: the source's ID, name and `available`. An error, or `None` from the lookup, means no source there: check the region, or stop and set it up first.

Then copy it into the region. Run the copy once: a second run fails with `InvalidAMIName.Duplicate`. After that error, the copy exists already: go on with the next block, which finds it by name, waits for it and tags it. The copy can take longer than the waiter's 10 minutes, after which the waiter gives up (`Waiter ImageAvailable failed: Max attempts exceeded`): run only the `wait` line again, until it returns.

```sh
NAMEW=zab-fleet-<YYYYMMDD>  # the source's name, or the day of the copy: a name no image of the region has
AMIW=$(aws ec2 copy-image --profile "$P" --region "$R" --source-region "$SRC_REGION" \
  --source-image-id "$SRC" --name "$NAMEW" \
  --tag-specifications "ResourceType=image,Tags=[{Key=zab-scope,Value=$SCOPE}]" \
                       "ResourceType=snapshot,Tags=[{Key=zab-scope,Value=$SCOPE}]" \
  --query ImageId --output text)
aws ec2 wait image-available --profile "$P" --region "$R" --image-ids "$AMIW"
echo "$R $AMIW"
```

**If you copied it without `--tag-specifications`,** or lost the shell: find the copy by its name, wait until it is `available` (until then its snapshots may not be listed yet), and tag it and its snapshots. Tagging again changes nothing:

```sh
R=<region>; NAMEW=<its zab-fleet-YYYYMMDD>   # again, if you lost the shell
AMIW=$(aws ec2 describe-images --profile "$P" --region "$R" --owners self \
  --filters "Name=name,Values=$NAMEW" --query 'Images[0].ImageId' --output text)
aws ec2 wait image-available --profile "$P" --region "$R" --image-ids "$AMIW"
SNAPS=$(aws ec2 describe-images --profile "$P" --region "$R" --image-ids "$AMIW" \
  --query 'Images[0].BlockDeviceMappings[].Ebs.SnapshotId' --output text)
aws ec2 create-tags --profile "$P" --region "$R" --resources "$AMIW" $SNAPS --tags "Key=zab-scope,Value=$SCOPE"
echo "$R $AMIW $SNAPS"
```

**Check the region,** once both exist, as `!new-workshop` reads it (ADMIN §2.9): exactly one group in the scope, the newest image in the scope, and the image's snapshots tagged. The first command prints exactly one line; the second, one line per scoped image of the region (one, until a newer copy), the newest last, which is the one `!new-workshop` takes; the last, one line per snapshot of the image (one), each ending in `$SCOPE`'s value. A snapshot line ending in `None` is untagged: tag it with `aws ec2 create-tags --profile "$P" --region "$R" --resources $SNAPS --tags "Key=zab-scope,Value=$SCOPE"`, then run the last command again.

```sh
aws ec2 describe-security-groups --profile "$P" --region "$R" --filters "Name=tag:zab-scope,Values=$SCOPE" \
  --query 'SecurityGroups[].[GroupId,GroupName]' --output text        # sg-…  zab-fleet
aws ec2 describe-images --profile "$P" --region "$R" --owners self --filters "Name=tag:zab-scope,Values=$SCOPE" \
  --query 'sort_by(Images,&CreationDate)[].[ImageId,Name,State]' --output text   # ami-…  zab-fleet-…  available
SNAPS=$(aws ec2 describe-images --profile "$P" --region "$R" --owners self \
  --filters "Name=name,Values=$NAMEW" --query 'Images[0].BlockDeviceMappings[].Ebs.SnapshotId' --output text)
aws ec2 describe-snapshots --profile "$P" --region "$R" --snapshot-ids $SNAPS \
  --query "Snapshots[].[SnapshotId,Tags[?Key=='zab-scope']|[0].Value]" --output text   # snap-…  <SCOPE>
```

### 6.2 The first workshop's image and group: their IDs

`admin.toml`'s entry names its region's image and group by ID (§7.2). Read them as `!new-workshop` would: the one group named `zab-fleet` in the scope, and the newest scoped image:

```sh
aws ec2 describe-security-groups --profile "$P" --region "$WR" \
  --filters "Name=tag:zab-scope,Values=$SCOPE" Name=group-name,Values=zab-fleet \
  --query 'SecurityGroups[].GroupId' --output text                          # one sg-…: §7.2's <SG_ID>
aws ec2 describe-images --profile "$P" --region "$WR" --owners self \
  --filters "Name=tag:zab-scope,Values=$SCOPE" Name=state,Values=available \
  --query 'sort_by(Images,&CreationDate)[-1].[ImageId,Name]' --output text  # ami-…  zab-fleet-…: §7.2's <AMI_ID>
```

Each prints one line. Anything else means §6.1 isn't done in `$WR`.

### 6.3 No key pair of the server's yet

The bootstrap imports `zab-admin-<WS>` from the server's new fleet key, and refuses a pair of that name with another key (`import_key_pair.py`). So it may not exist yet:

```sh
aws ec2 describe-key-pairs --profile "$P" --region "$WR" \
  --filters "Name=key-name,Values=zab-admin-$WS" --query 'KeyPairs[].KeyName'
# []
```

A name of an earlier server's: §13.1, "A new server, after a bootstrapped one".

### 6.4 Quotas in each region

Not part of the bootstrap, but an increase takes days. Each running `m7a.2xlarge` counts 8 vCPUs (ORGANIZERS §1.1 item 6). A VM launched since #917 holds no Elastic IP, only an address AWS assigns while it runs; one launched before holds an Elastic IP, running or stopped ([`workshop/aws/README.md`](../workshop/aws/README.md), "The VMs"). Count, per region, every workshop's VMs and spares, and the VMs kept after their workshop (for a month, or for 2026–27 to May 31, 2027: ORGANIZERS §5), which overlap the next workshop's:
- **vCPUs:** 8 per VM that may run at once;
- **Elastic IPs:** one per VM launched before #917, which keeps its address until it ends; none for a fleet launched since.

Read the region's two quotas, and request an increase (*Service Quotas* in the console) where they don't cover the count:

```sh
aws service-quotas get-service-quota --profile "$P" --region "$WR" --service-code ec2 \
  --quota-code L-1216C47A --query Quota.Value     # running On-Demand standard vCPUs
aws service-quotas get-service-quota --profile "$P" --region "$WR" --service-code ec2 \
  --quota-code L-0263D0A3 --query Quota.Value     # Elastic IPs
```

### 6.5 A new region, end to end

For a later workshop in a region the server doesn't serve yet. `!new-workshop` refuses such a region at once: ``region=<R> is not set up for the fleet: [global] regions are … (BOOTSTRAP §6 sets a region up; a deployer adds it)``. A region takes five steps, in this order: its AWS resources, the region in `admin.toml`, the role's policy, that `admin.toml` on the server, and a check through `!new-workshop`. `!new-workshop` never makes the `[global]` change itself (ADMIN §2.9).

**Who.** The account owner, with `$P`, for steps 1 and 3; a deployer for steps 2 and 4, on the laptop and over SSH (refresh the SSH rule first, §3.1); a global admin for step 5, in `#zab-admins`.

**When.** Any time. Step 4 restarts the bot, which cuts short a plan applying or approved on any of the server's bots, so its last block first holds every workshop's approvals until the restart, and waits until nothing is under way, 15 minutes at most, a plan's result and backup included, with the check `deploy.sh` runs (`--hold`, ADMIN §2.4 step 6, *A restart by hand*).

**The release the server runs,** whose loader and renderer the steps use, from its worktree (§9). Set `R` too, in the same shell:

```sh
R=<the new region>
V=$(ssh "$HOST" readlink /opt/zab-admin/current); V=${V##*/}; echo "$V"   # vX.Y.Z
G=$(git -C ~/zab verify-tag "$V" 2>&1 >/dev/null) && [ "$(git -C ~/zab for-each-ref --format='%(tag)' "refs/tags/$V")" = "$V" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '   # Good "git" signature for …; nothing: stop
[ -d ~/zab-"$V" ] || git -C ~/zab worktree add --detach ~/zab-"$V" "$V"
```

1. **The region's AWS resources,** by the account owner: §6.1 in the new region, with `R` as set above, the group `zab-fleet`, the image copied from a region set up already, and the check at its end. Then §6.4's quotas, with `$R` for `$WR`.
2. **`admin.toml`: the server's, plus the region,** on the laptop. Start from the server's file, not your copy: `!new-workshop` adds its entries on the server alone, and `!set-workshop` and `!set-server` change their lines there alone, so a copy installed without them would remove those workshops or undo those changes.

   ```sh
   scp "$HOST:/etc/zab-admin/admin.toml" ~/zab-admin/etc/admin.toml.server
   diff -u ~/zab-admin/etc/admin.toml ~/zab-admin/etc/admin.toml.server && echo same
   ```

   It prints `same`, or a diff of `+` lines, the `[[workshop]]` entries `!new-workshop` added since your copy was made, and of `-`/`+` pairs, each an `ami` or `gifts_step` line that `!set-workshop` changed (ADMIN §2.10), or a `files_host_url` line that `!set-server` added, changed or removed (ADMIN §2.11): the server's is right. Then take the server's, and add the region to `[global] regions`, keeping the others, as `regions = ["<a region>", "<the new region>"]`:

   ```sh
   cp ~/zab-admin/etc/admin.toml.server ~/zab-admin/etc/admin.toml
   ${EDITOR:-nano} ~/zab-admin/etc/admin.toml
   diff -u ~/zab-admin/etc/admin.toml.server ~/zab-admin/etc/admin.toml   # only the regions line: - old, + new
   cd ~/zab-"$V" && uv run python -m zab.admin.config --config ~/zab-admin/etc/admin.toml check && echo ok
   ```

   Any other `-` line in the first diff, or another changed value, is a change made on one side only: find out which is right before you go on. The last command prints `ok`; a refusal names the key and the rule.
3. **The role's policy,** by the account owner (ADMIN §5; the adminserver README, "The instance role's policies"). Render it twice, from the server's release, into new directories: from the server's file of step 2, which is what the policies in force were rendered from, and from your edited one. Compare the two. Nothing here reads `~/zab-admin/policies`, which a second machine (§15) doesn't have and either machine may hold an older render in:

   ```sh
   OLDP=~/zab-admin/policies.inforce; NEWP=~/zab-admin/policies.new; rm -rf "$OLDP" "$NEWP"
   cd ~/zab-"$V" && python3 -I workshop/adminserver/render_policy.py \
     --config ~/zab-admin/etc/admin.toml.server --out-dir "$OLDP" >/dev/null &&
     python3 -I workshop/adminserver/render_policy.py --config ~/zab-admin/etc/admin.toml --out-dir "$NEWP"
   diff -r "$OLDP" "$NEWP"
   ```

   The second render prints `…/zab-admin-N.json: <n> characters`, one line per file. The diff shows:
   - the new region added to the `Read` statement's `aws:RequestedRegion`;
   - the new region's statements (`<Region>Launch`, `…LaunchVolume`, `…LaunchFrom`, `…Create`, `…TagAtCreation`, `…Retag`, `…Fleet`, `…Volume`), their resources `arn:aws:ec2:<R>:*:…`;
   - often one more file: a managed policy holds a little under two regions (`MANAGED_LIMIT`, 6,144 characters), so a second region already needs `zab-admin-2.json`, which the diff lists as `Only in …`, and statements move between the files.

   Nothing else: no account number, no workshop's name, no action outside `ec2:`. Read every file with §10's listing, on `"$NEWP"/zab-admin-*.json` instead of `~/zab-admin/policies/zab-admin-*.json`, against §10's checklist, with the new region among `[global] regions`.

   Then apply it in an order that never leaves the role with less than either render grants. Every file carries every deny (§10), so the union of the two renders is safe, and the apply goes through it:
   1. **The new render, as temporary copies,** `zab-admin-next-N`, each created (or, left by an earlier run, updated to its file) and attached to the role. From here the role holds both renders, whatever happens next: a statement that moves from one file to another is never missing.
   2. **The policies themselves,** `zab-admin-N`: each created and attached if new, or given its file as a new default version. IAM keeps five versions of a managed policy, so where five exist the oldest that isn't the default is deleted first.
   3. **The policies the new render lacks** (a region or an instance type removed: §10, "Later"), detached and deleted, their other versions first, as IAM requires. That list comes from IAM's list of the role's policies, so a policy in force is never left attached, granting what it did, whatever this machine holds.

   Any failure stops the block where it is, and nothing after it runs: a failed replacement never lets a removal follow. Running the block again is safe, and goes on from the start. The role holds up to ten managed policies by default (the adminserver README, "The instance role's policies"), and the temporary copies count until the last block below removes them. The block prints only names and version IDs, never an ARN, which holds the account ID:

   ```sh
   upd() {   # policy $1 holds file $2, as its default version, and is attached to the role
     local arn old v
     arn=$(aws iam list-policies --profile "$P" --scope Local \
       --query "Policies[?PolicyName=='$1'].Arn" --output text) || return 1
     if [ -z "$arn" ]; then
       arn=$(aws iam create-policy --profile "$P" --policy-name "$1" --policy-document "file://$2" \
         --query Policy.Arn --output text) || return 1
       echo "$1: created"
     else
       if [ "$(aws iam list-policy-versions --profile "$P" --policy-arn "$arn" \
           --query 'length(Versions)' --output text)" -ge 5 ]; then
         old=$(aws iam list-policy-versions --profile "$P" --policy-arn "$arn" \
           --query 'sort_by(Versions[?!IsDefaultVersion],&CreateDate)[0].VersionId' --output text) &&
           aws iam delete-policy-version --profile "$P" --policy-arn "$arn" --version-id "$old" || return 1
         echo "$1: deleted $old"
       fi
       v=$(aws iam create-policy-version --profile "$P" --policy-arn "$arn" --policy-document "file://$2" \
         --set-as-default --query PolicyVersion.VersionId --output text) || return 1
       echo "$1: $v, now the default"
     fi
     aws iam attach-role-policy --profile "$P" --role-name zab-admin --policy-arn "$arn"
   }
   ok=1
   for f in "$NEWP"/zab-admin-*.json; do                 # 1. the new render, as temporary copies
     n=$(basename "$f" .json); upd "zab-admin-next-${n#zab-admin-}" "$f" || { ok=0; break; }
   done
   if [ "$ok" = 1 ]; then                                 # 2. the policies themselves
     for f in "$NEWP"/zab-admin-*.json; do upd "$(basename "$f" .json)" "$f" || { ok=0; break; }; done
   fi
   if [ "$ok" = 1 ]; then                                 # 3. those the new render lacks
     for n in $(aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
         --query 'AttachedPolicies[].PolicyName' --output text); do
       case $n in zab-admin-[0-9]*) ;; *) continue ;; esac
       [ ! -e "$NEWP/$n.json" ] || continue
       arn=$(aws iam list-policies --profile "$P" --scope Local \
         --query "Policies[?PolicyName=='$n'].Arn" --output text) &&
         aws iam detach-role-policy --profile "$P" --role-name zab-admin --policy-arn "$arn" || { ok=0; break; }
       for old in $(aws iam list-policy-versions --profile "$P" --policy-arn "$arn" \
           --query 'Versions[?!IsDefaultVersion].VersionId' --output text); do
         aws iam delete-policy-version --profile "$P" --policy-arn "$arn" --version-id "$old"
       done
       aws iam delete-policy --profile "$P" --policy-arn "$arn" && echo "$n: detached and deleted"
     done
   fi
   [ "$ok" = 1 ] && echo applied || echo "stopped: nothing after the failed step ran; run the block again"
   aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
     --query 'AttachedPolicies[].PolicyName' --output text
   ```

   It prints, for each file, `zab-admin-next-1: created` (or `…: v2, now the default` when an earlier run left it), then `zab-admin-1: v2, now the default` for a policy that exists (after `zab-admin-1: deleted v1` where five versions existed) and `zab-admin-2: created` for a new one, then, only for a render with fewer files, `zab-admin-3: detached and deleted`, then `applied`. The last command lists the new render's names, `zab-admin-1` … `zab-admin-N`, and their temporary copies, `zab-admin-next-1` … `zab-admin-next-N`. Then read each policy in force back, and compare it with its file, a temporary copy with the file it copies:

   ```sh
   for n in $(aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
       --query 'AttachedPolicies[].PolicyName' --output text); do
     A=$(aws iam list-policies --profile "$P" --scope Local --query "Policies[?PolicyName=='$n'].Arn" --output text)
     D=$(aws iam get-policy --profile "$P" --policy-arn "$A" --query Policy.DefaultVersionId --output text)
     aws iam get-policy-version --profile "$P" --policy-arn "$A" --version-id "$D" \
       --query PolicyVersion.Document --output json | python3 -I -c 'import json, os, sys; f = sys.argv[1]
   print(sys.argv[2], "same" if os.path.exists(f) and json.load(sys.stdin) == json.load(open(f)) else "DIFFERENT")' \
       "$NEWP/zab-admin-${n##*-}.json" "$n"
   done
   ```

   One line per policy, each `same`. `DIFFERENT` means the policy in force is not its file: run the apply block again. A `zab-admin-next-N` left by an interrupted earlier run whose render had more files than this one has no file here, so it reads `DIFFERENT` whatever you apply until the removal below deletes it. Once every other line says `same`, remove the temporary copies, the same way as the policies a render lacks:

   ```sh
   for n in $(aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
       --query 'AttachedPolicies[].PolicyName' --output text); do
     case $n in zab-admin-next-*) ;; *) continue ;; esac
     arn=$(aws iam list-policies --profile "$P" --scope Local \
       --query "Policies[?PolicyName=='$n'].Arn" --output text) &&
       aws iam detach-role-policy --profile "$P" --role-name zab-admin --policy-arn "$arn" || continue
     for old in $(aws iam list-policy-versions --profile "$P" --policy-arn "$arn" \
         --query 'Versions[?!IsDefaultVersion].VersionId' --output text); do
       aws iam delete-policy-version --profile "$P" --policy-arn "$arn" --version-id "$old"
     done
     aws iam delete-policy --profile "$P" --policy-arn "$arn" && echo "$n: detached and deleted"
   done
   aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
     --query 'AttachedPolicies[].PolicyName' --output text
   ```

   It prints `zab-admin-next-N: detached and deleted` for each copy, then exactly the new render's names. Then keep the new render as the one in force on this machine:

   ```sh
   rm -rf ~/zab-admin/policies && mv "$NEWP" ~/zab-admin/policies && rm -r "$OLDP"
   ```
4. **`admin.toml` on the server,** by a deployer, as root's 0644 file, after the server's own loader has checked it. Stage it first, and compare it with the server's: the one difference is the regions line. Anything more is an entry `!new-workshop` added since step 2: remove the staged file (`ssh "$HOST" rm -r "$T"`), and redo step 2.

   ```sh
   T=$(ssh "$HOST" mktemp -d) && scp ~/zab-admin/etc/admin.toml ~/zab-admin/etc/admin.toml.server "$HOST:$T/" && echo "$T"
   ssh "$HOST" "diff -u /etc/zab-admin/admin.toml $T/admin.toml"   # only the regions line
   ```

   Then check it with the server's loader, wait for the plans in flight (ADMIN §2.4 step 6), check that the server's file is still the one you copied in step 2 (`cmp`, after `sudo -v` has asked for your password, so that nothing waits between the two: a `!new-workshop`, `!set-workshop` or `!set-server` applied since, while the check waited too, would be lost, #1156), install it, and restart the bot. The bot reads `admin.toml` only when it starts; the starter and the collector restart themselves when the file changes, and the console reads it again at each request (ADMIN §1.2), so the bot is the one unit to restart. The command asks for nothing, but `-t` lets `sudo` ask for a password where one is set:

   ```sh
   ssh -t "$HOST" "/opt/zab-admin/current/.venv/bin/python -E -s -m zab.admin.config --config $T/admin.toml check &&
     sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --hold --wait 900 >/dev/null &&
     sudo -v && cmp /etc/zab-admin/admin.toml $T/admin.toml.server &&
     sudo install -o root -g root -m 0644 $T/admin.toml /etc/zab-admin/admin.toml && rm -r $T &&
     sudo systemctl restart zab-admin-bot.service &&
     sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check"
   ```

   It prints `The bots hold every workshop's approvals until their restart, and nothing else is under way: restart them now (#1298).`, then `No plan is in flight on the bots.` or the plans pending, which don't hold it, and ends `bot check: OK (<n> bots)`, the global bot and one per workshop. A pending plan's line there is the deploy's (`… it is STALE …`): this restart keeps the release, so it stays pending, and its approval rechecks it as any does. Your copy, `~/zab-admin/etc/admin.toml`, is now the server's, so the next deploy shows no `admin.toml` difference. Otherwise:
   - **`Not quiet after the wait: the hold is withdrawn, and nothing changed.`**: a plan was still applying, approved, ending or being planned after 15 minutes of `Approvals held; waiting for …` lines, or a request or a `!status` was under way, and nothing was installed. (After `The request can't be withdrawn (…)`, the line says `the hold lasts until its time`: the bots then refuse approvals until then, ADMIN §2.4 step 6.) Run this block again once it has ended.
   - **`unrecognized arguments: --hold`**: the running release's check has no hold (a release before #1298), and nothing was changed. Run the block with its check in that release's form, two checks 20 s apart, which ADMIN §2.4 step 6, *A restart by hand*, gives.
   - **`cmp` prints `… differ: byte <n>, line <n>`:** the server's `admin.toml` changed since step 2, and nothing was installed. Remove the staging directory, `ssh "$HOST" rm -r "$T"`, and redo step 2, then this step.
   - **The chain stops after the install,** at the restart or at `bot --check`: the server has the new `admin.toml`, and its bot may be down. Read why, and go back, as §13.4 step 3's *Otherwise* does for `release_repo`, with the new region out of the `regions` line in place of its line.
5. **The check,** by a global admin in `#zab-admins`: a `!new-workshop` plan for the new region, never approved. Any name no workshop has, any workshop of the server as `like=`, your own user ID as the organizer:

   ```
   !new-workshop region-check region=<the new region> like=<a workshop of the server> organizers=<your user ID>
   ```

   The plan's `Prerequisites:` read:

   ```text
     ok: security group sg-… (zab-fleet), tagged zab-scope=<SCOPE>
     ok: image ami-… (zab-fleet-…, made …), tagged zab-scope=<SCOPE>
     ok: the role may launch m7a.2xlarge from them in <the new region> (DryRun)
     ok: the role may import the key pair zab-admin-region-check (DryRun)
   ```

   then an `unchecked:` line about the channel names. Reject it with the `!reject` line its approval message gives. A `MISSING:` line refuses the plan instead, and names what is missing: §6.1's group or image (step 1), or the role's permission in the region (step 3).

## 7. `admin.toml`

### 7.1 Your choices in it

- **`admins`**, the global admins (ADMIN §2.1): you and the lead organizers, by user ID (§5.5). Every bot obeys them. A global admin's approval alone completes a destructive or server plan (ADMIN §2.5, D36):
  - `!new-workshop` is a global admin's (ADMIN §2.5, the server class);
  - with `organizers = []`, the first workshop's plans are the global admins' alone, each of whom approves a destructive one alone (`destructive_approvals = 2` binds two organizers who are not global admins; the loader refuses a workshop with neither a global admin nor that many approvers).
- **`deployers`**: you, and any other deployer: they deploy (§11) and get the encrypted backups by DM (§8.2).
- **`instance_types`**: `m7a.2xlarge` (`workshop/aws/README.md`, "The VMs"). The first is the default, and the role allows only these (ADMIN §5).
- **One workshop,** the first: `!new-workshop` adds the others (§7.3). Its `organizers` are its own organizers' user IDs, who act through its bot only; the global admins act through every bot, so they aren't listed.

### 7.2 The template

Write this to `~/zab-admin/etc/admin.toml`, and replace every `<…>` with §0's values and what §5.6 and §6.2 printed. Each field the loader (`src/zab/admin/config.py`) reads is here, so nothing falls back to a default. `tests/workshop/test_bootstrap_doc.py` loads this very block with the strict loader, filled with sample values, and renders its policy, so it can't drift from the loader. The real file is never committed (ADMIN §2.1).

<!-- tested: tests/workshop/test_bootstrap_doc.py loads this block -->
```toml
# ~/zab-admin/etc/admin.toml: the server's (docs/BOOTSTRAP.md §7). Never commit it.
provider = "aws"
admins = [<YOUR_USER_ID>, <ORGANIZER_USER_ID>]  # global admins (ADMIN §2.1): every bot obeys them
deployers = [<YOUR_USER_ID>]                 # SSH and deploy; get the backups by DM (ADMIN §1.7)
destructive_approvals = 2                    # ADMIN §2.5
plan_ttl_minutes = 10
release = "final"                            # signed final tags only: vX.Y.Z, never an rc
# where !upgrade-server fetches the signed tags (§13.4): the public zab repository's HTTPS
# address, anonymously; or a repository's SSH address, with the server's deploy key; optional
release_repo = "https://github.com/<RELEASE_OWNER>/<RELEASE_REPO>.git"
console_url = "https://<HOST>"               # the console (ADMIN §4); its host goes into the Caddyfile
# the files host !upgrade-files updates (ADMIN §1.6), once its bootstrap is done
# (workshop/files/README.md); optional: or delete, and set it later in #zab-admins with
# !set-server files_host_url=https://<FILES_HOST> (ADMIN §2.11)
files_host_url = "https://<FILES_HOST>"

[global]                                     # the fleet's scope (ADMIN §5); `Workshop admin`
scope = "<SCOPE>"                            # every fleet resource carries zab-scope=<SCOPE>
regions = ["<WR>"]                           # each set up once: its zab-fleet image and group
instance_types = ["m7a.2xlarge"]             # the role launches only these
tags = []                                    # no other scope tag (the test server: zab-role=test)
zuliprc = "/etc/zab-admin/secrets/global.zuliprc"
user_id = <GLOBAL_BOT_USER_ID>
email = "<GLOBAL_BOT_EMAIL>"
channels = [<ZAB_ADMINS_CHANNEL_ID>]

[[workshop]]
name = "<WS>"                                # the first workshop; !new-workshop adds the others
github_org = "<GITHUB_ORG>"                  # its participants' repositories (workshop/admin/README.md §1b)
refserve_url = "<FILE_SERVER_URL>"           # the central file server, which serves github_org (workshop/files/README.md)
roster = "/var/lib/zab-admin/ws/<WS>/roster.csv"
out_dir = "/var/lib/zab-admin/ws/<WS>/out"
organizers = []                              # its own organizers' user IDs (§7.1)
mention_after_s = 120                        # a turn this long or longer mentions its owner (ADMIN §2.1)
alerts_channel = <WS_ALERTS_CHANNEL_ID>      # #<WS>-fleet-alerts
channel = <WS_PARTICIPANTS_CHANNEL_ID>       # its participants' channel (§5.4); optional: or delete
# "Start here"'s first step, about gift plans, in its own words (ADMIN §2.1); optional: or delete,
# and set it later with !set-workshop (ADMIN §2.10)
gifts_step = "Accept any gift subscriptions: Claude Max (from Anthropic) and ChatGPT Pro (from OpenAI)."
spare_idle_stop = 10                         # a spare's idle stop, in minutes (ORGANIZERS §3.7)
[workshop.bot]                               # `Workshop admin · <WS>`
zuliprc = "/etc/zab-admin/secrets/bots/<WS>.zuliprc"
user_id = <WS_BOT_USER_ID>
email = "<WS_BOT_EMAIL>"
channels = [<WS_ORGANIZERS_CHANNEL_ID>]      # #<WS>-organizers
[workshop.aws]
region = "<WR>"
ami = "<AMI_ID>"                             # the region's image and group (§6.2)
security_group = "<SG_ID>"
instance_types = ["m7a.2xlarge"]
key_name = "zab-admin-<WS>"                  # imported by the server at the bootstrap
admin_keys = ["/etc/zab-admin/break-glass/zab-deployer.pub"]

# Later workshops are added by !new-workshop: docs/BOOTSTRAP.md §7.3.
```

### 7.3 New workshops, later: `!new-workshop`

Not at the bootstrap. After it, every new workshop is added in `#zab-admins` by a global admin's `!new-workshop` on `Workshop admin` (ADMIN §2.9, [`docs/NEW-WORKSHOP.md`](NEW-WORKSHOP.md)), with `like=<WS>` the first time:
- **Its plan** shows the new entry, copied from the `like=` workshop's, with the region's `zab-scope=<SCOPE>` image (the newest) and group (§6.1), and the organizers by user ID.
- **Its approval** takes a global admin (the requester may), and the phrase `new-workshop <name>` (ADMIN §2.5).
- **Its apply** creates the bot, both channels, the workshop's directories and its key pair, then installs the entry and restarts the bots, through the root helper.
- **Before it:** its region set up (§6.1) and among `[global] regions`, with the role's policy rendered for it: a new region is §6.5. A region that is set up needs nothing more in AWS.
- **After it:** the organizers' runbook, `docs/ORGANIZERS.md`, from the roster on (`!roster sync`, or `!roster import`), entirely on Zulip.

### 7.4 Check it

With `main`'s loader now; §9 checks again with the release's, which is the one that counts:

```sh
grep -n '<[A-Z_]*>' ~/zab-admin/etc/admin.toml        # prints nothing: every placeholder filled
cd ~/zab-main && uv run python -m zab.admin.config --config ~/zab-admin/etc/admin.toml check && echo ok
uv run python -m zab.admin.config --config ~/zab-admin/etc/admin.toml zuliprcs
```

`check` prints nothing, then `ok`. A refusal names the key and the rule. `zuliprcs` prints the two admin bots' key paths on the server, which §8.1's files mirror.

## 8. The secrets and the trust files

### 8.1 The secrets directory

`deploy.sh --bootstrap --secrets ~/zab-admin/secrets` installs these, and only these, as `root:zab-admin 0640` under `/etc/zab-admin/secrets/`: `provisioner.zuliprc`, `github-token`, and every zuliprc `admin.toml` names, at its path under `secrets/` (the adminserver README, "Deploying"; `install_secrets`). A missing one stops the bootstrap; an extra one is ignored, with a note.

**The GitHub token** (ADMIN §5; `workshop/admin/README.md` §1b), the server's own:
- resource owner: the workshops' GitHub organization, `github_org` in §7.2;
- **All repositories**;
- repository permissions **Administration: Read and write** and **Contents: Read and write** (Metadata read-only comes with them);
- an expiration after the last day any VM of the workshops it serves is kept: for 2026–27, after May 31, 2027 (ORGANIZERS §5).

Make it on github.com, as an owner of that organization: *Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token*, with the settings above. If the organization requires approval of fine-grained tokens, approve it under the organization's *Settings → Personal access tokens → Pending requests*. Administration write can delete any repository of the organization (ADMIN §5).

Save it without echoing it or keeping it in your history. **Run this line on its own, never inside a larger paste:** its `read` takes the next line the terminal gets, so a paste that goes on answers it with that line, and saves it instead of the token. At `token:`, paste the token alone and press Enter. Nothing echoes:

```sh
(umask 077; printf 'token: '; read -rs T; echo; printf '%s\n' "$T" > ~/zab-admin/secrets/github-token; unset T)
```

**Check the file,** without printing the token:

```sh
ls -l ~/zab-admin/secrets/github-token                   # -rw------- , one line
wc -c < ~/zab-admin/secrets/github-token                 # 94 (macOS pads it with spaces)
head -c 11 ~/zab-admin/secrets/github-token; echo        # github_pat_
```

A fine-grained token is 93 characters, so the file is 94 bytes with its newline. Any other size, such as `1` (an empty line), or another prefix means the save got no token, or not this one: run the save line again, by itself.

**Renewing it** before it expires is §16, which replaces one secret on the running server.

Then check the directory:

```sh
chmod -R go-rwx ~/zab-admin/secrets
cd ~/zab-admin/secrets && find . -type f | sort
```

<!-- tested: tests/workshop/test_bootstrap_doc.py compares this listing with what deploy.sh installs -->
```text
./bots/<WS>.zuliprc
./github-token
./global.zuliprc
./provisioner.zuliprc
```

### 8.2 The backup recipients (ADMIN §1.7)

After every change, each deployer gets `backup-<time>.tar.gz.age` by DM, encrypted to these keys. One `ssh-ed25519` public key per line, of a plain key file: yours is the dedicated key (§2.1). Check now that you can decrypt. The second line's `age -d` asks for the key's passphrase, so run it on its own, after the first:

```sh
cut -d' ' -f1,2 ~/.ssh/zab-deployer.pub > ~/zab-admin/etc/backup_recipients
echo decrypted | age -R ~/zab-admin/etc/backup_recipients | age -d -i ~/.ssh/zab-deployer   # decrypted
```

Each other deployer's key is a line of its own. Old backups are never deleted. A key removed from this file later, or suspected, therefore means rotating the participant bot keys (ADMIN §1.7).

### 8.3 The break-glass key

The dedicated key's public half. Every VM launched through the server gets it for `ubuntu` at first boot (`admin_keys`), so you reach the fleet without the server (ADMIN §1.7):

```sh
cp ~/.ssh/zab-deployer.pub ~/zab-admin/etc/break-glass/zab-deployer.pub
ls ~/zab-admin/etc ~/zab-admin/etc/break-glass
# admin.toml  allowed_signers  backup_recipients  break-glass      zab-deployer.pub
```

If an earlier key's file is there, under whatever name you gave it, remove it, such as `rm ~/zab-admin/etc/break-glass/<old>.pub`: the bootstrap installs every `.pub` of that directory on the server (`deploy.sh`'s `install_etc`).

## 9. The release: review and sign it

**`V` is the release you deploy:** a final `vX.Y.Z`, normally the newest, and `C` its commit on `main`, whose `pyproject.toml` says `version = "X.Y.Z"`. The steps from here rely on a final tag signed by a key of your `allowed_signers` (§2.2):
- `release = "final"` admits only `vX.Y.Z`; `deploy.sh` refuses an rc in production, and an unsigned or lightweight tag anywhere (ADMIN §1.6). Don't set `release = "rc"` to start earlier: that pattern is the gate.
- `deploy.sh` refuses a tag whose `pyproject.toml` names another version, so the commit must say `version = "X.Y.Z"`.
- It is the server's first release, so nothing earlier can be the review's base: you review every release path whole, from the empty tree, and `deploy.sh` runs without `--since`.

**Whose tag.** That depends on `ZAB_REPO`, the repository you deploy from (§1):
- **The public zab repository.** Each release there is one commit on `main`, with a tag signed by the maintainer's key, which [SECURITY.md, *Verifying a release*](../SECURITY.md#verifying-a-release) publishes, with its fingerprint, its `allowed_signers` line and the commands to check a tag. `deploy.sh` runs only a tag signed by a key of your `allowed_signers` (§2.2), and the maintainer's is one only if you add that line, which you do only if you take the maintainer's review of each release as yours (ADMIN §1.6). Otherwise you review that commit, then sign a tag of your own, of the same name, on the same commit, in your clone alone. You never push it. `deploy.sh` sends the server the tag from your clone, never from GitHub, so nothing else changes. `C` is the commit the public tag names: once the block below has fetched it, `git -C ~/zab rev-parse "$V^{commit}"` prints it.
- **A repository whose releases you tag yourself,** such as your own fork or mirror: `C` is the release's commit on its `main`, untagged until you sign it, and you push your tag there.

```sh
V=<release>                     # vX.Y.Z, final
git -C ~/zab fetch origin --tags
C=<release-commit>              # its commit on main: the public tag's commit, or your release's
git -C ~/zab merge-base --is-ancestor "$C" origin/main && echo on main
git -C ~/zab show "$C:pyproject.toml" | grep '^version'        # version = "X.Y.Z", $V without its v
git -C ~/zab worktree add --detach ~/zab-"$V" "$C"
less ~/zab-"$V"/workshop/adminserver/deploy.sh                 # read it whole before you run it
~/zab-"$V"/workshop/adminserver/deploy.sh --review "$C" --etc ~/zab-admin/etc --out ~/zab-admin
```

Once you have signed a tag of the public repository, every `git fetch origin --tags` prints a `[rejected]` line for it, `vX.Y.Z -> vX.Y.Z (would clobber existing tag)`, keeps yours, and exits 1: that is expected, and the fetch still brings everything else, but never chain it with `&&`. Never fetch with `--force`, which would put the public tag back over yours.

`--review` pages the diff of every release path. It first shows one line per file, `P` for each privileged one; then the privileged files' diff (with `uv.lock` and `build-constraints.txt` as their changed packages and pins, never their hashes), every file that became privileged since the base (whole, once), and the rest. It writes that review beside the diff (`….review`), and ends with:

```text
The reviewed diff, the empty tree..<first 12 of C>, is ~/zab-admin/zab-admin-empty..<first 12 of C>.diff
  SHA-256 <hex>; release tree <hex> (<n> paths of workshop/adminserver/release-paths)
Sign it once reviewed, then verify it:
  git -C ~/zab-vX.Y.Z tag -s vX.Y.Z -m "zab vX.Y.Z" <C>
  git -C ~/zab-vX.Y.Z tag -v vX.Y.Z
Only after the Good line, push it, chained behind tag -v again:
  git -C ~/zab-vX.Y.Z tag -v vX.Y.Z >/dev/null 2>&1 && git -C ~/zab-vX.Y.Z push origin vX.Y.Z
```

Its last five lines are two headers, each with the commands to paste under it, in any directory: they name the clone `deploy.sh` read, as an absolute path (here the worktree, which shares `~/zab`'s tags and `origin`), the version of C's own `pyproject.toml` and all of C. The push runs only behind a `tag -v` that passes, so the three command lines pasted at once push nothing when the tag doesn't verify (#968). An older release's `deploy.sh` prints the push unchained, `git -C … push origin vX.Y.Z`, under one header, `Sign it once reviewed, then verify and push it:`: never paste that line with the other two. Where C's `pyproject.toml` has no single `version = "X.Y.Z"` line, the review prints `No tag command:` and the reason instead.

**If the clone has the tag already,** the review says `No tag command: … already has a tag vX.Y.Z` instead. `git -C ~/zab tag -v "$V"` says whose it is:
- **`Good "git" signature with ED25519 key SHA256:gTGOWot/…`, then `No principal matched.`, with SECURITY.md's fingerprint:** the public repository's tag, which you fetched, signed by the maintainer's key, which your `allowed_signers` doesn't list. Sign your own on the same commit, below.
- **`Good "git" signature for <email>`, a line of your `allowed_signers`, and the `tag` line after `type commit` naming `$V`:** yours, from an earlier run, or the maintainer's, with SECURITY.md's address, if you added SECURITY.md's line. Go on to the check after the signing.
- **`Good "git" signature with ED25519 key SHA256:…`, then `No principal matched.`, with another fingerprint:** a valid signature by a key outside your `allowed_signers`: another signer's. It starts `Good` too, but names no `<email>`, and `tag -v` exits 1, as `deploy.sh`'s check refuses it. `deploy.sh` accepts another signer's tag only if that key is a line of your `allowed_signers` (§2.2). Add their line only if you take their review of the release as yours (ADMIN §1.6). Otherwise sign your own on the same commit, as for the public repository's tag.
- **`error: no signature found`:** a tag with no signature, which `deploy.sh` refuses (`not signed with an SSH key`): not the public repository's, whose tags are signed. A failed `tag -s` can leave one. When the agent doesn't hold the key, ssh-keygen falls back to the key file that §2.3's `user.signingkey` names, and asks for its passphrase. If that fails too, as with no agent and no terminal, git 2.43 prints the error (`error: Enter passphrase: Load key "…": incorrect passphrase supplied to decrypt private key?`), exits 0, and makes the tag anyway, unsigned. Delete it, `git -C ~/zab tag -d "$V"`, load the key into the agent (§2.1), and sign again.

Any other output is a signature that doesn't verify. Read the review first, whichever it is. Keep the SHA-256: the bootstrap prints the same one for the same base. **What you certify by signing** (ADMIN §1.6; DECISIONS D31, D32): that this is the release's commit, which passed the checks your process requires (the maintainer's releases pass CI, the reviews and the end-to-end suite), and that you read its privileged surface yourself: `deploy.sh`, the systemd units, `sysusers.conf`, `tmpfiles.conf`, the nftables rules, the Caddyfile and `render_policy.py` (or its policy, §10), and the further files `workshop/adminserver/privileged-paths` lists: the root helper's `confighelper.py`, `config.py` and `checks.py`, `pyproject.toml`, `build-constraints.txt`, and `uv.lock` through its summary by package. The review marks them all `P`. Read every line of those, then sign.

**In a repository whose releases you tag yourself,** sign and verify, then push. The review printed the same commands, its push chained as below; a `tag -s` that fails (no key in the agent) makes an unsigned tag and exits 0, so never paste an older review's unchained push line with the other two:

```sh
git -C ~/zab tag -s "$V" -m "zab $V" "$C"
git -C ~/zab tag -v "$V"                       # Good "git" signature for <email> with ED25519 key …
```

Only once `tag -v` has printed that Good line, the push, chained behind `tag -v` again, so that a tag that doesn't verify is never pushed:

```sh
git -C ~/zab tag -v "$V" >/dev/null 2>&1 && git -C ~/zab push origin "$V"
```

**From the public repository,** replace its tag with yours, in your clone alone, and never push it: the public repository keeps its own tag, and yours serves your deploys. The order is the fetch of the first block, the review, then these four lines together. The `tag -d` removes only your clone's copy of the public tag, and `tag -s` signs the same commit right after it: between the two, any fetch, with `--tags` or without, brings the public tag back, since tags follow the commits a clone already has.

```sh
git -C ~/zab tag -v "$V" 2>&1 >/dev/null       # Good "git" signature with ED25519 key SHA256:gTGOWot/…, No principal matched.
git -C ~/zab tag -d "$V"
git -C ~/zab tag -s "$V" -m "zab $V" "$C"
git -C ~/zab tag -v "$V"                       # Good "git" signature for <email> with ED25519 key …
```

The first line prints only the signature's two lines: the maintainer's, `Good "git" signature with ED25519 key SHA256:gTGOWot/…` with SECURITY.md's fingerprint, then `No principal matched.` If a fetch did run between them, start again from the review: it says `No tag command` again, and `tag -v` prints the maintainer's signature again. A second machine of yours signs the same release again in its own clone, with the same key (§15, step 7).

The worktree `~/zab-$V` is the tag's commit, so deploy from it. Check `admin.toml` again with the release's loader:

```sh
cd ~/zab-"$V" && uv run python -m zab.admin.config --config ~/zab-admin/etc/admin.toml check && echo ok
```

## 10. The role's policies, rendered on the laptop

From the signed release and your `admin.toml` (the adminserver README, "The instance role's policies"; ADMIN §5), with the system's Python alone: the script needs only its standard library, so nothing else of the tree runs (ADMIN §1.6). The output names no account:

```sh
cd ~/zab-"$V" && python3 -I workshop/adminserver/render_policy.py \
  --config ~/zab-admin/etc/admin.toml --out-dir ~/zab-admin/policies
ls ~/zab-admin/policies                        # zab-admin-1.json …
```

**Read them before you create anything.** This is the one place where a person checks ADMIN §5's scope. List each statement:

```sh
python3 -I - ~/zab-admin/policies/zab-admin-*.json <<'EOF'
import json, sys
for path in sys.argv[1:]:
    for s in json.load(open(path))["Statement"]:
        print(path.rsplit("/", 1)[-1], s["Sid"], s["Effect"], s["Action"], s.get("Resource"),
              json.dumps(s.get("Condition", {}), sort_keys=True))
EOF
```

Each file must hold:
- **the five denies:**
  - `DenyServer`: every `ec2:` action on anything tagged `zab-admin`;
  - `DenyServerTag`: any request that tags `zab-admin`;
  - `DenyScopeRetag`: no `workshop`, `zab-scope` or `zab-admin` tag outside creation, so nothing is ever tagged into the scope after it exists;
  - `DenyUntag`: no `DeleteTags`;
  - `DenyExistingInterface`: no `RunInstances` on `arn:aws:ec2:*:*:network-interface/eni-*`, an existing network interface, in any region: a launch creates its own, and never takes another service's address and security groups;
- **every Allow scoped** to the fleet's tag `zab-scope` = `<SCOPE>`, with two exceptions, as ADMIN §5 says:
  - `Read`: the `Describe` calls, on `*`, limited to `aws:RequestedRegion` in `[global] regions`;
  - `LaunchNetwork`: the subnet and network interface of `RunInstances`, unconditioned (the interface only as the launch creates it: `DenyExistingInterface`);
- **a `workshop` tag, never a workshop's name:** every scoped Allow but `LaunchFrom` (the region's image and group, and the key pairs) also requires that what it creates or acts on carries some `workshop` tag (`"Null": {"aws:…Tag/workshop": "false"}`). No workshop's name appears anywhere: IAM doesn't tell one workshop's VMs from another's, the server's code does (ADMIN §5);
- **`[global] regions` only** (here `<WR>`): every resource is `arn:aws:ec2:<region>:*:…` of one of them, or `*` for the denies and `Read`, except `DenyExistingInterface`'s, which denies in every region. No account number;
- **`[global] instance_types` only** (here `m7a.2xlarge`): the launch's `ec2:InstanceType`;
- **no `iam:` action,** and nothing outside `ec2:`.

`tests/workshop/test_bootstrap_doc.py` checks the same on §7.2's template, filled with sample values. Then create one managed policy per file and attach each to the role:

```sh
for f in ~/zab-admin/policies/zab-admin-*.json; do
  n=$(basename "$f" .json)
  arn=$(aws iam create-policy --profile "$P" --policy-name "$n" --policy-document "file://$f" \
    --query Policy.Arn --output text) &&
    aws iam attach-role-policy --profile "$P" --role-name zab-admin --policy-arn "$arn"
done
aws iam list-attached-role-policies --profile "$P" --role-name zab-admin --query 'AttachedPolicies[].PolicyName'
```

Every file carries every deny, so no file grants alone what the denies forbid. The bootstrap needs these attached: it imports the first workshop's key pair with the role (§6.3).

**From here, the role holds EC2 power** over every resource in `[global] regions` that carries `zab-scope=<SCOPE>` and some `workshop` tag: start, stop, terminate and modify (ADMIN §5). Nothing carries them until the first launch, but the bootstrap's key pair.

**Later,** when `[global]` changes (a region, the scope or an instance type): §6.5's steps 2–4, with that change in place of the region. A release that changes what the renderer writes, as the one with `!grow-disk` did, says so in its upgrade notes (`CHANGELOG.md`). Step 3 renders the policies in force and the new ones, and applies the new ones in an order that never grants less than either: new files attached first, then the existing ones replaced, then the policies the new render lacks, listed from IAM, detached and deleted (left attached, they would still grant what they did). A new workshop in a region that is set up changes nothing here (ADMIN §2.9).

## 11. `deploy.sh --bootstrap`

Refresh the SSH rule first (§3.1), as before every deploy. Run it from the tag's own worktree (its server half must be the tag's `deploy.sh`, byte for byte). About 10 minutes. **Run it on its own, never inside a larger paste:** it pages the diff, then waits for you to type the tag, and whatever a paste holds after it would go to the pager, or answer the prompt:

```sh
~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc \
  --bootstrap --secrets ~/zab-admin/secrets --out ~/zab-admin "$V"
```

**What it shows,** on the laptop first:
1. **The checks** (ADMIN §1.6), silent when they pass: `$V` is an annotated tag signed by a key of your `allowed_signers`, named `$V` in the tag object itself, matching `release = "final"`, and its `pyproject.toml` says the same version. A refusal is one line, `deploy.sh: <reason>`, such as `vX.Y.Z: not signed by a key in …/allowed_signers`.
2. **The reviewed diff,** paged, the same as §9's, then its file and `SHA-256 <hex>`. Compare the hash with §9's.
3. **`Type vX.Y.Z to deploy it to <host>:`** Type the release's name, then Enter. Anything else stops it, `deploy.sh: not confirmed`, before it changes anything on the server.

Then, on the server, through `sudo`:
- the packages (`python3 git caddy openssh-client age nftables curl`), and your `etc/` files installed under `/etc/zab-admin/`;
- the same checks again, with the server's own copies of `allowed_signers` and `admin.toml`;
- `uv` 0.13.7, pinned by SHA-256; then the users, the directories and the IMDS rule;
- the build at `/opt/zab-admin/releases/vX.Y.Z`, by `zab-build`, then `selfcheck: OK`, `waker selfcheck: OK, <n> modules` and `archive_check: selfcheck ok`. Where this command built it once already (a run that stopped after its build, below), it says `Using the finished install of vX.Y.Z, <commit>, as it is: a release once built is never built again (#1464).` in place of the build, then the same three checks;
- the secrets and the fleet key, with one line per workshop of `admin.toml`, here one: `zab-admin-<WS>: imported, tagged workshop=<WS>, zab-scope=<SCOPE>`;
- `/opt/zab-admin/current is vX.Y.Z.`, then the units' restart.

**Success** is that last line, no `deploy.sh:` line after it, and exit status 0 (`echo $?`).

**If it stops** on an error:
- **Before `current is vX.Y.Z`** (a missing secret, a refused key pair import, a failed self-check), nothing is current: fix the cause and run the same command again. Every step is idempotent. A release whose build had finished is kept, and the command again uses it as it is.
- **After it,** the release is installed and current, and a second `--bootstrap` is refused (`… already runs vX.Y.Z: deploy without --bootstrap`). `deploy.sh` names what failed and, for what is left of the deploy (its record, its units' install, or the units that did not start), the lines to run on the server once the cause is fixed: run those (ADMIN §2.4 step 6).

**If it was cut** (a Ctrl-C, a closed terminal, a dropped connection) **or killed** (`kill -9`, a power loss), before `current is vX.Y.Z` or after it, neither case above applies: a run cut so may not have ended every step it started (#1422). After a single Ctrl-C whose last lines say what to run on the server, run those as they say (ADMIN §2.4 step 6). Otherwise (no such lines, or lines a second Ctrl-C cut), ask what `current` names, under the deploy lock, and go on as §13.4's bullet for a `deploy.sh` killed outright says (*A `deploy.sh` that doesn't end after a Ctrl-C*): no `current` at all is a first bootstrap cut before its switch, and this release one cut after it.

**Then place the fleet wheel,** which `!rollout` needs. It is built on the laptop with the pinned build backend:

```sh
~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --wheel "$V"
```

Run it on its own as well. Once the wheel is built, it prints its SHA-256 and asks `Type vX.Y.Z to place it on <host> for !rollout:`: type the release's name. It ends with `Placed zulip_agent_bridge-X.Y.Z-py3-none-any.whl for !rollout: SHA-256 <hex>.`

**If `!rollout` or `!adopt-spare` ever refuses a wheel that is there** (`!status` says so of `!adopt-spare` ahead), because `deploy.sh`'s record doesn't name it (`… can't be checked: …, doesn't name it`) or its bytes aren't those recorded (`… is damaged (…)`), the line ends with one command, `cd ~/zab-vX.Y.Z && ssh -t "$HOST" … --wheel vX.Y.Z` (#1462). It ends the record's last line, onto which a release before 0.2.27 would write (a full disk can have cut it short; otherwise this adds a blank line, which every reader skips), moves the server's copy aside, into `/var/lib/zab-admin/releases/`, then runs that release's `--wheel`, as above. `--wheel` alone changes nothing there: `deploy.sh` never replaces a wheel it finds, nor records it.
- Run it on your machine, as you run `--wheel`, once no `!rollout` or `!adopt-spare` applies, with `$HOST` set and that release's worktree there: `git -C ~/zab worktree add --detach ~/zab-vX.Y.Z vX.Y.Z` makes a missing one. Without the worktree, or where the record can't be written (a full disk), it stops before it moves anything. While a deploy holds the server's lock, it waits for that deploy's end without a word.
- If it doesn't end in `Placed …`, send the `!rollout` or `!adopt-spare` again and do what its line says now: this command again, or, for `no wheel for vX.Y.Z on this server: deploy.sh --wheel first`, that release's `--wheel` alone, as above.

**Then seal `~/zab-admin/secrets`** with §14: from here it is needed only to replace a secret (§16), and no machine keeps it in plaintext.

## 12. First checks

**On the server** (refresh the SSH rule first if hours have passed, §3.1):

```sh
ssh "$HOST" 'readlink /opt/zab-admin/current; systemctl is-active zab-admin-imds.service caddy.service zab-admin-starter.socket zab-archive-check.socket zab-admin-bot.service zab-admin-collector.service zab-console.service zab-waker.service'
# /opt/zab-admin/releases/vX.Y.Z, then eight lines: active
ssh -t "$HOST" sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check
# bot check: OK (2 bots)
ssh "$HOST" 'sudo journalctl -u zab-waker.service -n 5 --no-pager'
# no error: the waker idles on a config with no workshop until the first !waker on
ssh "$HOST" 'sudo nft list table inet zab_imds >/dev/null && echo imds rule; sudo -u nobody curl -sS -m 5 http://169.254.169.254/latest/meta-data/'
# imds rule, then curl: (7) Failed to connect …: only root, zab-admin and zab-starter reach IMDS
```

`bot --check` names whatever it refuses (an owner, a mode, a key whose `GET /users/me` disagrees with `admin.toml`). Fix that before anything else.

**From the laptop:**

```sh
curl -sS -o /dev/null -D - "https://$HOST/" | head -1   # HTTP/2 303, and no certificate error
aws ec2 describe-key-pairs --profile "$P" --region "$WR" \
  --filters "Name=key-name,Values=zab-admin-$WS" \
  --query "KeyPairs[].[KeyName,Tags[?Key=='workshop']|[0].Value,Tags[?Key=='zab-scope']|[0].Value]" --output text
# zab-admin-<WS>  <WS>  <SCOPE>
```

**`HTTP/2 303`** (to `/login`): Caddy passes every request to the console on `127.0.0.1:8090`. The check is a `GET`: the console answers a `HEAD` `405`. A `curl` built without HTTP/2 prints `HTTP/1.1 303 See Other` instead; that is the same answer. A status line, any status, proves that DNS reaches the server and that Caddy holds a valid certificate for the name. A certificate or name error, and no status line, is the failure: check §4's records, and Caddy's log (`ssh "$HOST" sudo journalctl -u caddy.service -n 20 --no-pager`).

**In Zulip,** in `#<WS>-organizers`, in a topic such as `bot check` (ORGANIZERS §1.3). Each answer ends with the audit footer `audit #… · chain …`:

| Send | Answer |
|---|---|
| `!help` | `**<WS>'s bot** takes:`, then every command |
| `!version` | ``zab vX.Y.Z · release `final` · <n> global admins``, then `- <WS>: <WR>, <n> organizers, its bot user <id>` |
| `!status all` | `❌ this workshop's roster has no participants yet: nothing to select` |
| `!roster show` | with a participants' channel (`channel`, §7.2): ``The roster has no participants yet: `!roster sync`.``; without one: ``The roster has no participants yet: `!roster import`, with the CSV attached.`` |
| `!plans` | `No plan is pending on this bot.` |

In `#zab-admins`, `!help` answers `**the server's bot** takes:`, and `!version` lists the one workshop, `<WS>`.

No bot may post `⚠ subscribed here, but not recognized by this bot: …` in a `membership` topic. If one does, fix that channel's subscribers (§5.4).

**The first backup** comes by DM after the first apply that changes a workshop's files, such as a `!roster sync` or `!roster import`. Decrypt it once, as the adminserver README's "Backups and recovery" says, to know your key works.

**What comes next** is not the bootstrap:
- the first workshop's organizers' runbook, [`docs/ORGANIZERS.md`](ORGANIZERS.md), from the roster on (`!roster sync`, or `!roster import`);
- new workshops through `!new-workshop` (§7.3), and a new region first where one needs it (§6.5).

## 13. Rollback, and what never to do

### 13.1 If a step fails

- **§3 (AWS):** each resource is found by its tag (§3.7). To start over, remove them in this order:

  ```sh
  aws ec2 modify-instance-attribute --profile "$P" --region "$RS" --instance-id "$I" --no-disable-api-termination
  aws ec2 terminate-instances --profile "$P" --region "$RS" --instance-ids "$I"
  aws ec2 wait instance-terminated --profile "$P" --region "$RS" --instance-ids "$I"
  aws ec2 release-address --profile "$P" --region "$RS" --allocation-id "$ALLOC"
  aws ec2 delete-security-group --profile "$P" --region "$RS" --group-id "$SG"
  ```

  The role and instance profile can stay. To remove them too: `aws iam remove-role-from-instance-profile`, `delete-instance-profile`, `detach-role-policy` and `delete-policy` for each `zab-admin-N`, `delete-role-policy` for an inline policy such as `AWSRevokeOlderSessions` (§13.3, step 2), then `delete-role`. EC2 may refuse a terminate for some minutes after the protection is lifted (#378): run it again.
- **§6.1 (a region's group or image):** remove a wrong one in its region, `aws ec2 delete-security-group --group-id …`, or `aws ec2 deregister-image --image-id …` and then `aws ec2 delete-snapshot` for its snapshot, and make it again.
- **§9 (a wrong tag, before you pushed, or one of the public repository's, which you never push):** `git -C ~/zab tag -d "$V"`, and sign again. After a push, don't move it: anyone may have fetched it. Make the next release instead.
- **§11, before `current`:** fix the cause and run the same command again (§11).
- **§11, after `current`:** the release is installed and current. After an error, fix what `deploy.sh` names, then run the lines it printed for what is left (§11's *If it stops*). After a cut or a kill, §11's *If it was cut* says what to read first.
- **A `deploy.sh` upgrade or downgrade, from your machine:**
  - **It stopped on an error:** where it printed lines to run on the server, fix the cause it names, then run those (ADMIN §2.4 step 6). Where it printed none and `current` had not moved (no `… current is vX.Y.Z.`), the server runs what it ran: fix the cause and run the same command again. Where the deploy itself had ended and only the wheel's own run failed (`vX.Y.Z is deployed on <host>; its wheel, …, may not be placed, …`), the command under its last `paste:` is one for your machine, not for the server: it places the wheel, or says that it is there.
  - **It was cut** (a Ctrl-C, a dropped connection) **or killed** (`kill -9`, a power loss, or the way out of the hang of #1388): where a single Ctrl-C or dropped connection let it print its lines whole, run those. Otherwise ask what `current` names, under the deploy lock, before anything else, and go on as §13.4's bullet *A `deploy.sh` that doesn't end after a Ctrl-C* says for each answer, the wheel's own run (`--wheel`) among them.
- **An in-band upgrade (`!upgrade-server`) that failed:** before the switch, nothing changed, and its plan's result says why; request it again once fixed. After the switch, the release is current, and the result names what `deploy.sh` left undone: fix it over SSH, as for §11. If the bots don't come back in the new release, or the bot restarted while the apply ran, §13.4's *After an applied upgrade* gives the commands.
- **A new server, after a bootstrapped one:** the old server's key pairs stay, one per workshop, `zab-admin-<name>` in its region. The new bootstrap refuses them (§6.3). Once the old server is gone, delete them first: `aws ec2 delete-key-pair --profile "$P" --region <its region> --key-name zab-admin-<name>`, for each workshop of the new `admin.toml`, as the harness does (`aws_rig.drop_key_pairs`).
- **A key pasted where it shouldn't be:** regenerate it at once, and install the new one on the server: §16, whose step 1 regenerates each kind of key, and whose step 5 deletes a GitHub token.
- **A server lost, or that may be compromised:** §13.3. A compromised one is stopped through AWS, never over SSH, its role's policies detached and its keys revoked.

### 13.2 Never

These hold before, during and after the bootstrap. They keep the deployment's keys where no coding agent can reach them (ADMIN §1.4).

- Never run any of this from a machine where coding agents run, or give an agent the account's profile, the server's SSH access, or any key here. The dedicated key is never on such a machine (§2.1).
- Never add a personal key to §2.1's agent, or use one for zab.
- Never paste a zuliprc, the token or a private key into a chat, Zulip, an issue, a PR, an agent's session or a shell command line. Never commit `admin.toml`, `etc/` or `secrets/`.
- Never forward your SSH agent or X11 to the server, and never copy AWS credentials or an SSH private key onto it.
- Never admit SSH from an agent machine's address, or from anywhere wide, in `zab-admin`. On a network you share with one, your address is its address (§3.1).
- Never tag the server, its volume, its Elastic IP or its group `workshop=…` or `zab-scope=…`. The `zab-admin` tag keeps them out of the role's reach and out of every teardown.
- Never subscribe `zab-provisioner` to `#zab-admins` or to a `#…-organizers` channel, and never give it a role above Moderator (§5.1).
- Never keep `~/zab-admin/secrets` in plaintext between uses (§14), or copy it, or the bundle, into a synced folder.
- Never deploy from a checkout of `main`, or with a `deploy.sh` you haven't read.
- Never set `release = "rc"` in production.
- On the server, never `nft flush ruleset` or a bare `nft -f /etc/nftables.conf`: apply firewall changes with `systemctl reload nftables` (the adminserver README, "IMDS").

### 13.3 A server that is lost, or may be compromised

**Which case.**
- **Compromised,** or suspected. Signs (ORGANIZERS §8.3): a plan or result that nobody requested, an audit footer whose number goes back, warnings about subscribers nobody added. Run steps 1 to 6 at once, in order, then step 7. Never over SSH: a sudo password typed on the server would be handed over too. A compromised server is never used again.
- **Lost:** gone, or unreachable, and not suspected. The VMs and the participants' agents keep running, but the waker went with the server: a VM that idle stop powers off stays off until you start it (`power.py`, [`workshop/aws/README.md`](../workshop/aws/README.md)). Run steps 4 and 5, then step 7. First read the old instance in EC2, with §3.7's `$I`: `aws ec2 describe-instances --profile "$P" --region "$RS" --instance-ids "$I" --query 'Reservations[0].Instances[0].State.Name' --output text`. With `$I` `None`, §3.7 found no live instance of the server: it is gone, and there is nothing to read. An error, such as `ExpiredToken`, is no answer: renew the session, and read again. If it says `running` or `pending`, run step 1 before anything else: while it runs, its bots answer beside the new ones, its waker starts VMs, and an organizer's `!adopt-spare` or `!start spares` acts on the spares while step 5 lists and protects them. Step 5's protection and step 7's removal of `spares.json` are needed after a lost server too: on the new server `!teardown spares` would end a spare handed over by hand, which the restored roster doesn't name: protection and step 7's removal of `spares.json` prevent it. Nothing is stopped after a lost server.
- **One deployer** runs this section, so that the organizers get one list of slugs and tags (step 7). The others do nothing on these workshops, by hand or otherwise, until step 7 is done.

1. **Stop it through AWS,** with §3.7's `$I`. Its bots, waker and console stop with it:

   ```sh
   aws ec2 stop-instances --profile "$P" --region "$RS" --instance-ids "$I" \
     --query 'StoppingInstances[0].CurrentState.Name' --output text      # stopping
   ```
2. **Detach the role's policies,** by the account owner, so that the role's credentials, wherever they were copied, can do nothing more:

   ```sh
   for arn in $(aws iam list-attached-role-policies --profile "$P" --role-name zab-admin \
       --query 'AttachedPolicies[].PolicyArn' --output text); do
     aws iam detach-role-policy --profile "$P" --role-name zab-admin --policy-arn "$arn"
   done
   aws iam list-attached-role-policies --profile "$P" --role-name zab-admin --query 'AttachedPolicies[].PolicyName'   # []
   ```

   Then revoke the role's active sessions, in the IAM console, *Roles → zab-admin → Revoke sessions*: it adds an inline policy, `AWSRevokeOlderSessions`, that denies every credential issued before now, so that none the old server held works again once step 7 attaches policies.
3. **Revoke the keys it held,** which work from any machine. Open the bundle first (§14, "Open it"), and put each new key in `$S/secrets/` as §16's step 1 does:
   - **the provisioner's key,** which owns every participant bot and every admin bot, and so can read, regenerate or give away their keys: signed in as `zab-provisioner` (§5.1), *Personal settings → Account & privacy → API key → Manage your API key → Generate new API key*;
   - **the admin bots' keys,** in the same session (§5.3): *Personal settings → Bots*, each admin bot's *Regenerate API key*;
   - **the GitHub token:** on github.com, as its owner, *Settings → Developer settings → Personal access tokens → Fine-grained tokens*, the server's token, *Delete*; then a new one with §8.1's settings.

   Keep them off any server until step 7.
4. **The server's fleet key,** on every VM it launched, through each workshop's key pair, `zab-admin-<name>`. Save its public half from one of them, then delete every one, each in its region, so that no launch authorizes the key again, and so that step 7's bootstrap can import its own (`import_key_pair.py` refuses a pair of that name with another key):

   ```sh
   R=<a workshop's region>; N=<that workshop's name>
   [ -s ~/zab-admin/fleet-key.pub ] || aws ec2 describe-key-pairs --profile "$P" --region "$R" \
     --key-names "zab-admin-$N" --include-public-key --query 'KeyPairs[0].PublicKey' --output text > ~/zab-admin/fleet-key.pub
   grep -q '^ssh-ed25519 ' ~/zab-admin/fleet-key.pub &&
     aws ec2 delete-key-pair --profile "$P" --region "$R" --key-name "zab-admin-$N"
   ```

   Run it once per workshop of the server. It deletes a key pair only once `~/zab-admin/fleet-key.pub` holds the key, one `ssh-ed25519 …` line; if the file holds anything else, remove it and run the block again.
5. **Take the key off the VMs,** over your break-glass key, per workshop, with its directory from the latest backup: the roster, the pinned host keys and `out/`. The `age` line asks for your key's passphrase, so it is a block of its own:

   ```sh
   B=<the latest backup-….tar.gz.age, from its DM>; WS=<a workshop>
   W=$(mktemp -d) && age -d -i ~/.ssh/zab-deployer "$B" | tar -xzf - -C "$W" "ws/$WS"
   ```

   A row launched since #917 names its VM by its `instance`, whose address `join_server.py` reads from EC2: hence boto3, the fleet account's profile, the workshop's region and a `--scope-tag` for each of its scope tags (`admin.toml`'s `[global] tags`, and `workshop=`). With `R` that workshop's region, as in step 4, and `SCOPE=<the fleet's scope>`:

   ```sh
   cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/admin/join_server.py \
     --roster "$W/ws/$WS/roster.csv" --known-hosts "$W/ws/$WS/out/known_hosts" \
     --region "$R" --scope-tag "workshop=$WS" --scope-tag "zab-scope=$SCOPE" \
     --identity ~/.ssh/zab-deployer --server-key ~/zab-admin/fleet-key.pub --remove --dry-run
   ```

   The dry run says `would remove 1` on each row; then run it without `--dry-run`, which says `ok: removed 1` and ends `N of N ok`. A stopped VM fails to connect, `FAILED: alice's VM i-… is stopped: it has an address only while it runs`: start it by hand (`power.py`), and run again. A row whose VM is gone, replaced since the backup say, fails with `FAILED: alice's VM i-… is not a live VM of the workshop's scope`: the listing below finds its VM now.

   **§13.3 ends no VM.** A spare may be a participant's VM: a hand-over by hand keeps the spare's tag, and is named only in a deployer's copy of the roster (ORGANIZERS §7.2), which no backup holds. No command decides what becomes of the VMs that the listing below calls `UNPLACED`, the old spares among them: a deployer decides each by hand, and this guide gives no steps for it. ORGANIZERS §7.2 has a spare handed over by hand ended only once its row's work is synced, and any old spare may be one. Until a VM is decided, it stays as this step leaves it: protected, as every VM of the workshop's scope is, and, after a compromise, stopped if it may still have the old key. Such a VM counts as decided only once the old key is off it, or it has been ended.

   **Protect every VM of the scope,** in both cases, right after main's run, the dry run first; add a `--tag` for each other tag of `[global] tags`:

   ```sh
   cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/aws/protect.py \
     --region "$R" --tag "workshop=$WS" --tag "zab-scope=$SCOPE" --dry-run
   ```

   Without an `--only`, `protect.py` selects every VM with a `participant` tag and lists anything else as `skip`; turning protection on reads no roster. The dry run says, for each VM, `alice i-… (running): would set termination protection on`, or, for one that EC2 shows protected already, `alice i-… (running): would set termination protection on again (EC2's reads can lag, #378)`, and ends `dry run: nothing changed`. Then run the same without `--dry-run`: it says `… set termination protection on`, or `… on again (EC2's reads can lag, #378)`, then `reading it back until EC2 shows it, for 300 s at most` and, per VM, `alice i-…: termination protection on: set; EC2 shows it now`. Every teardown, the bot's included, then lists each VM `keep`, and no bot command lifts a spare's protection (`!protect` takes no spare).

   **List what the backup doesn't name,** read-only: every live VM of the workshop's scope, each with what the copy of the backup says of it, by the scripts' own rules (`aws_common`). Add a `Name=tag:K,Values=V` filter for each other tag of `[global] tags`:

   ```sh
   cd ~/zab-main && aws ec2 describe-instances --profile "$P" --region "$R" --output json \
     --filters "Name=tag:workshop,Values=$WS" "Name=tag:zab-scope,Values=$SCOPE" Name=tag-key,Values=participant \
       Name=instance-state-name,Values=pending,running,stopping,stopped |
     python3 -I -c 'import json, sys; sys.path.insert(0, "workshop/aws")
   from aws_common import Naming, has_participant, is_spare_name, owner_problem, participants, read_roster, slug_of, tags_of
   rows = read_roster(sys.argv[1], ips=False); naming = Naming(rows)
   host = {slug_of(r): r.get("host", "") for r in participants(rows)}
   vms = [i for r in json.load(sys.stdin)["Reservations"] for i in r["Instances"] if has_participant(i)]
   live = {s for i in vms for s, _ in naming.of(i) if not owner_problem(s, i, host=host[s])}
   for i in vms:
       tag, named = tags_of(i)["participant"], naming.of(i)
       if len(named) > 1:
           what = "UNPLACED: named by the rows " + " and ".join(s for s, _ in named)
       elif named:
           slug, how = named[0]
           if owner_problem(slug, i, host=host[slug]) or (how.startswith("its ip") and is_spare_name(tag)):
               what = f"UNPLACED: the row {slug} names it by {how[4:]}, but it is tagged {tag}"
           else:
               what = f"row {slug} (by {how.split()[1]})"
       elif is_spare_name(tag):
           what = "UNPLACED: a spare no row names"
       elif tag not in host:
           what = f"UNPLACED: no row {tag}"
       elif tag in live:
           what = f"UNPLACED: a second VM tagged {tag}"
       else:
           what = f"UNPLACED: the row {tag} names no live VM"
       print(i["InstanceId"], i["State"]["Name"], i.get("LaunchTime", "?"), tag, what)' "$W/ws/$WS/roster.csv"
   ```

   One line per VM: its instance, state, last start and `participant` tag, then what it is. The last start is EC2's `LaunchTime`, which every start of a stopped VM renews: it says when the VM last started, not when it was made, so a VM made before the backup and started since, as main's run has you start a stopped one, shows that start. The admin server, or anything else without a `participant` tag, is never listed (`has_participant`).
   - `row alice (by instance)`, or `(by ip)` for a row launched before #917: one row names the VM, its owner check passes (`aws_common.owner_problem`), and a VM named by its address isn't a spare. Its VM lost the key if alice's line in main's run says `ok`.
   - `UNPLACED: <why>`: every other VM, which this section doesn't settle:
     - `a spare no row names`: a spare as the backup has it, one launched since, or one handed over by hand;
     - `the row alice names no live VM`: alice's VM, adopted, launched or replaced since the backup;
     - `no row alice`: the VM of a row the backup lacks;
     - `a second VM tagged alice`: a stray, or one the server's role made before step 2;
     - `the row alice names it by ip …, but it is tagged bob`, or a spare's tag: an address alice's row kept when its own VM went, now another VM's (#604);
     - `named by the rows alice and bob`: two rows name one VM, and `join_server.py` refuses both (ORGANIZERS §7.2, "One VM, one row").

   **After a compromise, stop what may still have the old key:** each running VM of an `UNPLACED` line (a `pending` one: run the listing again once it says `running`), and each row whose line in main's run isn't `ok` after its retry, but one that names no live VM: `… is not a live VM of the workshop's scope`, `no VM of the workshop's scope has its address … in EC2`, or `skip: no VM in the roster` (its VM, if it has one, is an `UNPLACED` line). An `UNPLACED` VM is stopped by the instance the listing printed: the block reads it again in EC2, within the scope, and stops it only if that read gives it back as a participant's VM or a spare, by the listing's own rule (`has_participant`). It refuses a malformed ID, or none, an ID of another scope, and a VM whose `participant` tag is missing or blank or that has a `zab-admin` tag; and where EC2's read fails, for an unknown ID (`InvalidInstanceID.NotFound`) or an expired session (`ExpiredToken`), it says so under EC2's own error: copy the ID again, or renew the session, and run it again. Nothing is stopped then. Add a filter for each other tag of `[global] tags`:

   ```sh
   VM=i-…   # the instance of one UNPLACED line that runs
   if ! [[ $VM =~ ^i-[0123456789abcdef]{8,17}$ ]]; then echo "stop: '$VM' is no instance ID: nothing stopped"
   elif ! VM_READ=$(aws ec2 describe-instances --profile "$P" --region "$R" --instance-ids "$VM" \
          --filters "Name=tag:workshop,Values=$WS" "Name=tag:zab-scope,Values=$SCOPE" Name=tag-key,Values=participant \
          --output json); then echo "stop: EC2's read failed, above: nothing stopped"
   elif ! (cd ~/zab-main && python3 -I -c 'import json, sys; sys.path.insert(0, "workshop/aws")
   from aws_common import has_participant
   read = [i for r in json.load(sys.stdin)["Reservations"] for i in r["Instances"]]
   sys.exit([i["InstanceId"] for i in read if has_participant(i)] != sys.argv[1:])' "$VM" <<< "$VM_READ"); then echo "stop: '$VM' is no VM of the workshop's scope: nothing stopped"
   else aws ec2 stop-instances --profile "$P" --region "$R" --instance-ids "$VM" --query 'StoppingInstances[0].CurrentState.Name' --output text; fi
   ```

   It says `stopping`, or a refusal that ends `nothing stopped`: `stop: '…' is no instance ID`, `stop: EC2's read failed, above`, or `stop: '…' is no VM of the workshop's scope`, the last also where `~/zab-main` is missing or the import from it fails, with that error above it. `power.py --stop --only zab-spare-N` can't take its place: it refuses a spare that `spares.json` lacks, and can't name a VM that no row names. A row that isn't `ok` is stopped by its slug, with the backup's roster; add a `--tag` for each other tag of `[global] tags`:

   ```sh
   cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/aws/power.py --roster "$W/ws/$WS/roster.csv" \
     --region "$R" --tag "workshop=$WS" --tag "zab-scope=$SCOPE" --stop --only alice   # each slug whose line wasn't ok
   ```

   It says `alice i-… (running): stop requested`, then `stop 1, unchanged 0, failed 0`. After a lost server nothing is stopped: the key isn't compromised, and those VMs keep running, with their agents, though the new server doesn't manage the `UNPLACED` ones: each waits for a deployer to decide it by hand.

   Note the tags of the `UNPLACED` lines, which step 7 gives to the organizers; and, after a compromise, the workshop and slug of each row whose line in main's run is left other than `ok` or one that names no live VM (above): if there is one, step 7 stops before the new bots start, and its wait is for those rows. Then `rm -r "$W"`: it holds personal data and bot keys, and nothing after reads it.

   **What the key reached,** after a compromise. It logs in as `ubuntu`, which has sudo, so the server could read anything on the VMs it reached, the participants' agent sign-ins included: where that matters, the participants sign their agents out and in again, or revoke those sessions in their accounts. The server's role could also act as root on every VM of its scope, through the VM's user data. Removing the key undoes neither: where it matters, replace the VMs once their work is on GitHub.
6. **The participant bots' keys, and every other key of a bot `zab-provisioner` owns,** which the server held or could read: until step 3, its provisioner key could read the current key of every one of them (`GET /bots`), every participant bot of every workshop, the bots of a row added since the backup among them, and any bot that key made. Give them all a new key now, from the laptop, with step 3's new provisioner key, the admin bots aside: `regenerate_bots.py` leaves each bot whose e-mail is in `$S/secrets/global.zuliprc` or a `$S/secrets/bots/*.zuliprc`, the admin bots' keys step 3 saved, and regenerates every other bot that `GET /bots` lists, keeping none of the new keys. It reads no roster, no name decides which bot gets a new key, and it runs once for the server, not per workshop. The dry run first:

   ```sh
   cd ~/zab-main && uv run python workshop/admin/regenerate_bots.py \
     --zuliprc "$S/secrets/provisioner.zuliprc" --admin-secrets "$S/secrets" --dry-run
   ```

   It says `as zab-provisioner (<its user ID>)`, then a line for each bot, `left: admin bot <name> <<e-mail>> (<file>)` for each admin bot of step 3 and `would regenerate: <name> <<e-mail>>` for every other, then the lines to read, and last `would regenerate N of N bots; left A admin bots`. The lines to read:
   - `WARNING: … is named like an admin bot, but no zuliprc under … holds its e-mail`: an admin bot that step 3 missed, if it is one. Regenerate its key as step 3 does, save it in `$S/secrets/bots/`, and run the dry run again: the run would give it a key that nobody saved.
   - `WARNING: … is left as the admin bot of …, but isn't named like one`: the dry run and the run then exit 1, and the pass hasn't ended, since a provisioning run finds a row's bots by name and could take an admin bot under a participant bot's name for that participant's. Either a file of `$S/secrets/` holds another bot's e-mail, and the run would leave that bot the key the server could read: put that admin bot's own zuliprc there, as step 3 saves it. Or it is an admin bot under another name: give it back its name, `Workshop admin` or `Workshop admin · <its workshop>`, in step 3's session, *Personal settings → Bots*. Then run the dry run again.
   - `look at: …`: a bot unlike those zab makes, for the reasons the line gives: not a generic bot, a type neither listing gives, or a name after no slug and no admin bot. It may still be zab's, renamed, or listed without its type: find out whose it is. The run regenerates it like any other. Deactivate one that is nobody's only after the run, in step 3's session, *Personal settings → Bots*: deactivated before, the run would skip it, since `GET /bots` lists active bots alone, and a reactivation would bring back the key the server could read (ADMIN §3.3).
   - `note: …'s bot <…> is not among the provisioner's active bots`: that admin bot isn't `zab-provisioner`'s, or is deactivated: one made by another account is that account's to regenerate (ADMIN §1.7).
   - `FAILED: <name> <<e-mail>>: <why>`: a bot whose user ID neither `GET /users` nor `GET /users/{its e-mail}` gives: the run would fail on it too.

   Then the same without `--dry-run`: each line `would regenerate` reads `regenerated: <name> <<e-mail>>`, and the last `regenerated N of N bots; left A admin bots`. A `FAILED: <name> <<e-mail>>: <why>` line leaves that bot's key unknown, new or not, and the run then ends `; F FAILED: run it again` and exits 1: run it again, which gives every bot a new key once more, and loses nothing, since it kept no key. A bot it fails on again may still have the key the server could read: give it a new key by hand, signed in as `zab-provisioner`, *Personal settings → Bots*, its *Regenerate API key*, downloading nothing. The pass has ended once a run without `--dry-run` exits 0, or once a run has printed its last line, `regenerated … bots; left A admin bots; F FAILED: run it again`, and no `WARNING: … The pass exits 1 until then`, and each bot of its `FAILED:` lines has had a new key by hand since.

   **What it costs.** The VMs' bridges now hold dead keys, and the participants' agents don't answer, until step 7 rolls new ones out: on the new server, each workshop's bot writes the rows' keys to `out/` with `!provision zulip all` (§17's step 7, without its pass over every bot). A row it refuses is skipped, and gets none there: its agents stay silent until a deployer rebinds it (ADMIN §2.5) and rolls out.

   **What it doesn't undo.** It changes no subscription: a user whom the old provisioner key subscribed to a sandbox, which `zab-provisioner` may add subscribers to, stays subscribed (#1489).

   Then seal the bundle again (§14's block, `D="$S"`).
7. **A replacement server.** It is a bootstrap into an account that holds the old server's resources, and it has not been run end to end: read each step it names before you run it. Where it differs from a first bootstrap:
   - **The old instance, its address and its group:** §13.1's first block removes them, once you have looked at a compromised one.
   - **§3,** without §3.2: the role and its instance profile exist, and §3.3 finds your key pair. **§4** changes the A record to the new Elastic IP. **§3.6** changes the `HostName` of your `~/.ssh/config` entry: a second entry would lose to the first.
   - **§5:** only §5.6, with your keys: the bots and channels exist. After a lost server, regenerate each admin bot's key that your bundle lacks, those `!new-workshop` made, as step 3 does.
   - **§6:** only §6.2, and §6.3's check, which finds no key pair once step 4 has run.
   - **§7:** your copy of `admin.toml`, which the backups don't hold. It lacks any workshop `!new-workshop` added, and any line `!set-workshop` or `!set-server` changed, since you last fetched the server's (§15, step 6): add each from the plan that made it, which showed the entry (§7.3) or the line old and new (ADMIN §2.10, §2.11).
   - **§8** with the bundle's secrets (§14, "Open it"), step 3's new ones after a compromise. **§9** for the release.
   - **§10:** render as there, into `NEWP=~/zab-admin/policies.new`, and read it with §10's listing, on `"$NEWP"/zab-admin-*.json`. Then apply it with §6.5's step 3 (the apply block, its read-back and the removal of the copies), not §10's `create-policy` loop: the policies `zab-admin-N` exist, and `create-policy` refuses their names. Then `rm -rf ~/zab-admin/policies && mv "$NEWP" ~/zab-admin/policies`.
   - **§11 and §12,** then the restore of the latest backup (the adminserver README, "Backups and recovery"). From §11 to the restore's first `systemctl` line, which stops them, the new server's bots run with no roster and no record: send them no command until the restore has ended. Between its `sudo tar -xzpf` and its `sudo systemctl enable --now`, on the server, remove each workshop's restored `spares.json`, the path whole, with `WS` set there to each workshop's name in turn:

     ```sh
     sudo rm /var/lib/zab-admin/ws/"$WS"/out/spares.json
     ```

     `No such file or directory` is fine for a workshop that never had spares. §13.3 takes each workshop's `roster` and `out_dir` to be `ws/<name>/roster.csv` and `ws/<name>/out`, as `!new-workshop` makes them; for another, use its own paths throughout. With no `spares.json`, the new server offers, starts, adopts and ends no spare from before: `fleet.read_spares`, `power.py` and `teardown.py --spares-file` read a missing file as none. Never `cd` into `ws/`, or glob under it, in your own shell, `sudo`'s arguments included: it is `zab-admin`'s, 0700, so your shell can't read it, and a `*` there reaches `sudo` unexpanded.

     **After a compromise, the new bots start only if step 5 left no row, in any workshop of this server, whose line in main's run is other than `ok` or one that names no live VM.** Then no row of the restored roster reaches a VM that may still have the old key. Otherwise it would: `!start`, `!rollout` and `!trust-fix`, which start a stopped VM, `!waker on` and `!retire` all find a row's VM by its `instance` or `ip`, `all` included, whatever its protection or the waker, and §17's step 7 starts and rolls out to `all`. So otherwise stop here, before the restore's `sudo systemctl enable --now`. §11's bootstrap enabled and started both units, with no roster row yet and so no VM to act on; the restore's first `systemctl` line, `sudo systemctl disable --now zab-waker.service zab-admin-bot.service`, stopped and disabled both: `systemctl is-enabled zab-admin-bot.service zab-waker.service` says `disabled` twice. A reboot then starts neither; every deploy enables and starts both again (`deploy.sh`'s `restart`), so deploy nothing to this server while it waits. The bots, the restore's last step and the rest of step 7 wait until no row of the restored roster reaches a VM that may still have the old key, and a deployer has decided by hand each VM that step 5 stopped, for which this guide gives no steps (step 5). The participants' agents have no working keys until then; the bots then start with the restore's own `sudo systemctl enable --now zab-admin-bot.service zab-waker.service`, which also has them start at each boot again. After a lost server no VM was stopped, and the bots start with that line at once.

     The restore's last step gives the VMs the new server's fleet key over your break-glass key: `describe-key-pairs --include-public-key` prints it, as in step 4, into a file other than the old key's; it runs `join_server.py` with the backup's `roster.csv` and `out/known_hosts`, decrypted again as step 5 does. Then `!waker on` again for the VMs that had it, since the backups don't hold the waker's opt-ins.
   - **The organizers,** once the bots answer: in each workshop's organizers channel, post the tags of the listing's `UNPLACED` lines. For as long as an `UNPLACED` line stands, its VM not yet decided by a deployer by hand (step 5), nobody sends `!launch` for those, `!launch all` included, nor `!retire` with `unsynced`, nor `spares=` anywhere in that workshop: a launch may write a VM that still has the old key into its row, where any start, `all`'s included, would then run it; a `!retire` with `unsynced` ends whatever VM carries the row's tag; and a `spares=` may record an old spare again. A late joiner gets a VM of their own, a `!launch` of their row. Every VM of the scope is protected now: a `!teardown` of a row needs a `!protect off` of it first; `!retire` and the month end lift it themselves. Each of them selects by the `participant` tag, so none reaches a VM handed over by hand, which keeps its spare's tag: ORGANIZERS §7.2 says how that one ends.
   - **After a compromise,** once the new bots start (above), the restored `out/` holds the participant bots' keys of before step 6, which no longer work: on the new server, run §17's step 7 without its pass over every bot, which step 6 made: `!start all`, then in each workshop `!provision zulip all` (`!provision zulip hold all` while held), then `!waker on all` and the rollout, then its check of the keys.

### 13.4 The in-band upgrade: the deploy key, `release_repo`, and when `deploy.sh` is still the way

Once the server runs a release with it (its `deploy.sh` has `--in-band`), a deployer upgrades the server in-band: `!upgrade-server vX.Y.Z sha256=<your review's SHA-256>` in `#zab-admins`, approved by one deployer (ADMIN §1.6, #569). The server fetches the release from `release_repo`, a public repository anonymously over HTTPS, or any repository over SSH with a deploy key of its own, checks it as `deploy.sh` does, and installs it with the release's own `deploy.sh`, its fleet wheel included. Nothing reaches the server over SSH. `deploy.sh` from your machine stays the bootstrap (§11) and the fallback (below).

**What it guards.** The server installs only a release signed by a key of its own `allowed_signers` that its `release` pattern allows, newer than the one it runs: the in-band upgrade only goes forward, and `downgrade` is refused. A rollback is `deploy.sh --downgrade` from your machine (*After an applied upgrade*, below). `sha256=` makes your request install only the diff you reviewed, from the base you reviewed it from. It is no secret, though: a refused plan shows the right value. So it keeps an honest request to its review; it is no barrier against a compromised bot, whose limit is the signature.

**Two forms.** `release_repo` names a GitHub repository in one of two forms (#959):
- **`https://github.com/<OWNER>/<REPO>.git`, a public repository,** fetched anonymously over HTTPS, GitHub authenticated by the server's CA certificates. No deploy key, and nothing to add on GitHub: any server may name a public repository its deployers don't own. Skip the setup's steps 1 and 2.
- **`git@github.com:<OWNER>/<REPO>.git`, any repository, a private one included,** over SSH with the server's deploy key, which only the repository's owner, or an admin of it, can add (steps 1 and 2), and GitHub's host keys pinned in the release.

Either way the server installs only tags signed by a key of its own `allowed_signers`: the form decides how the tags travel, never which are trusted. No user, token, port or other host is taken, and a refusal never shows the value. The HTTPS form needs a running release whose loader takes it: an older one refuses it at step 3's checks (`release_repo: expected …`), so keep the SSH form until the server runs one that does.

**Which repository:**
- **The public zab repository,** by its HTTPS address, `https://github.com/<OWNER>/<REPO>.git` of the address `README.md`'s install line gives, or, for its owner's server, by its SSH address with a deploy key: the server fetches the published releases there, one commit each, whose tags are signed with the key SECURITY.md publishes, a key of that server's `allowed_signers`. Nothing is pushed for the server: a release's tag is there once it is published, signed and pushed by the maintainer's publication of the release, the maintainer's `upgrade.py --publish` (the adminserver README). A deployer's `upgrade.py`, without `--publish`, pushes only to their clone's origin. The running release's tag there must name the commit the server's `deploys.jsonl` records for it, which holds for a release deployed from the public repository's commit. A server that runs one deployed from another repository's commit, such as the clone the release was first tagged in, first takes one hand deploy of a published release (*Onto the public repository's commits*, below).
  With the maintainer's signature (SECURITY.md's line in your `allowed_signers`, §2.2), this is the repository for any server, by its HTTPS address.
- **A repository whose releases you tag yourself** (§9), which you own: that repository, by its HTTPS address if it is public.
- **Otherwise,** the public repository's releases, signed by you (§9): your tags aren't in the public repository, so a **repository of your own** holds them, private (the SSH form) or public (the HTTPS form). Make it once, with `gh` signed in as its owner (`--public` for a public one). It prints `https://github.com/<OWNER>/<REPO>`:

  ```sh
  gh repo create <OWNER>/<REPO> --private --description "zab release tags for the admin server"
  ```

Either way, set it in this shell for the steps below, with the release the server runs (`!version` names it):

```sh
RR=<the repository's address>   # https://github.com/<OWNER>/<REPO>.git, or git@github.com:<OWNER>/<REPO>.git
RUNNING=<release>               # vX.Y.Z, the release the server runs
G=$(git -C ~/zab verify-tag "$RUNNING" 2>&1 >/dev/null) && [ "$(git -C ~/zab for-each-ref --format='%(tag)' "refs/tags/$RUNNING")" = "$RUNNING" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '   # Good "git" signature for …; nothing: stop
```

Where it prints nothing, stop: `git -C ~/zab tag -v "$RUNNING"` says why (§9). Where that says `error: tag 'vX.Y.Z' not found.`, run `git -C ~/zab fetch -q origin --tags`, then the check again. Then the release's worktree, from that checked tag, which the steps below run from:

```sh
[ -d ~/zab-"$RUNNING" ] || git -C ~/zab worktree add --detach ~/zab-"$RUNNING" "$RUNNING"
```

**Set it up once, after a `deploy.sh` deploy of a release with it.** Step 3 restarts the bot, which cuts short a plan applying or approved on any of the server's bots, so its last block first holds every workshop's approvals until the restart, and waits until nothing is under way, 15 minutes at most (`--hold`, ADMIN §2.4 step 6, *A restart by hand*). From another network, refresh the SSH rule first; it prints §3.1's lines:

```sh
~/zab-"$RUNNING"/workshop/adminserver/ssh-rule.sh
```

1. **The deploy key, on the server** (the SSH form alone: with the HTTPS form, go to step 3). The private key stays there, root's, 0600 (`ssh-keygen`'s default); its `.pub` is 0644:

   ```sh
   ssh -t "$HOST" "sudo ssh-keygen -q -t ed25519 -N '' -C zab-release -f /etc/zab-admin/secrets/release-key && sudo cat /etc/zab-admin/secrets/release-key.pub"
   ```

   It prints one line, `ssh-ed25519 AAAA… zab-release`. If it asks `Overwrite (y/n)?`, the key is there already: answer `n`, then print its line with `ssh -t "$HOST" sudo cat /etc/zab-admin/secrets/release-key.pub`.
2. **That line, as a read-only deploy key of `release_repo`,** by its owner. It prints `true`, read-only:

   ```sh
   gh api -X POST repos/<OWNER>/<REPO>/keys -f title=zab-admin-server -f key='<the line above>' -F read_only=true --jq .read_only
   ```

   Or the repository's *Settings → Deploy keys → Add deploy key*, with *Allow write access* unchecked.
3. **`admin.toml`: the server's, plus `release_repo`.** Start from the server's file, not your copy: `!new-workshop` adds its entries on the server alone, and `!set-workshop` and `!set-server` change their lines there alone, so a copy installed without them would remove those workshops or undo those changes. It prints `same`, or a diff of `+` lines, the `[[workshop]]` entries `!new-workshop` added since your copy was made, and of `-`/`+` pairs, each an `ami` or `gifts_step` line that `!set-workshop` changed (ADMIN §2.10), or a `files_host_url` line that `!set-server` added, changed or removed (ADMIN §2.11): the server's is right. Any other `-` line, or another changed value, is a change made on one side only: find out which is right before you go on:

   ```sh
   scp "$HOST:/etc/zab-admin/admin.toml" ~/zab-admin/etc/admin.toml.server
   diff -u ~/zab-admin/etc/admin.toml ~/zab-admin/etc/admin.toml.server && echo same
   ```

   Take the server's, add the line `release_repo = "<RR's value>"` before its first `[` table, and check it with the release's loader. (`files_host_url` needs no such edit: from 0.2.24 on, the first release whose loader takes it, `!set-server` sets it from Zulip, ADMIN §2.11.) The diff shows that one `+` line, and the check ends `ok`:

   ```sh
   cp ~/zab-admin/etc/admin.toml.server ~/zab-admin/etc/admin.toml
   ${EDITOR:-nano} ~/zab-admin/etc/admin.toml
   diff -u ~/zab-admin/etc/admin.toml.server ~/zab-admin/etc/admin.toml   # only: +release_repo = "<RR's value>"
   cd ~/zab-"$RUNNING" && uv run python -m zab.admin.config --config ~/zab-admin/etc/admin.toml check && echo ok
   ```

   Stage it, with the server's file as you copied it, and compare it with the server's. The diff shows the same one `+` line:

   ```sh
   T=$(ssh "$HOST" mktemp -d) && scp ~/zab-admin/etc/admin.toml ~/zab-admin/etc/admin.toml.server "$HOST:$T/" && echo "$T"
   ssh "$HOST" "diff -u /etc/zab-admin/admin.toml $T/admin.toml"   # only the release_repo line
   ```

   Then check it with the server's loader, wait for the plans in flight, check that the server's file is still the one you copied (`cmp`, after `sudo -v` has asked for your password, so that nothing waits between the two: a `!new-workshop`, `!set-workshop` or `!set-server` applied since your copy would be lost, #1156), install it, and restart the bot, which reads `admin.toml` only when it starts:

   ```sh
   ssh -t "$HOST" "/opt/zab-admin/current/.venv/bin/python -E -s -m zab.admin.config --config $T/admin.toml check &&
     sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --hold --wait 900 >/dev/null &&
     sudo -v && cmp /etc/zab-admin/admin.toml $T/admin.toml.server &&
     sudo install -o root -g root -m 0644 $T/admin.toml /etc/zab-admin/admin.toml && rm -r $T &&
     sudo systemctl restart zab-admin-bot.service &&
     sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check"
   ```

   It prints `The bots hold every workshop's approvals until their restart, …`, then `No plan is in flight on the bots.` or the plans pending, and ends `bot check: OK (<n> bots)`. A pending plan's line there is the deploy's (`… it is STALE …`): this restart keeps the release, so it stays pending, and its approval rechecks it as any does. Your copy is now the server's. Then, and only then:

   ```sh
   rm ~/zab-admin/etc/admin.toml.server
   ```

   Otherwise:
   - **`Not quiet after the wait: the hold is withdrawn, and nothing changed.`**: a plan was still applying, approved, ending or being planned after 15 minutes of `Approvals held; waiting for …` lines, or a request or a `!status` was under way, and nothing was installed. (After `The request can't be withdrawn (…)`, the line says `the hold lasts until its time`: the bots then refuse approvals until then, ADMIN §2.4 step 6.) Run this block again once it has ended.
   - **`unrecognized arguments: --hold`**: the running release's check has no hold (a release before #1298), and nothing was changed. Run the block with its check in that release's form, two checks 20 s apart, which ADMIN §2.4 step 6, *A restart by hand*, gives.
   - **`cmp` prints `… differ: byte <n>, line <n>`:** the server's `admin.toml` changed after your `scp`, and nothing was installed. Remove the staging directory, `ssh "$HOST" rm -r "$T"`, and start this step again from its first block.
   - **The server's check prints a loader error** (`admin.toml: …`): nothing was installed, and
     the bot runs as before. Fix the line in your copy, run the local check above again, then
     the staging block and this block.
   - **The chain stops after the install,** at the restart or at `bot --check`: the server has
     the new `admin.toml`, and its bot may be down. Read why:

     ```sh
     ssh "$HOST" 'systemctl status zab-admin-bot.service --no-pager | head -5; sudo journalctl -u zab-admin-bot.service -n 30 --no-pager'
     ```

     Then the way back. Copy the server's file again, the one just installed, so that the `cmp`
     compares with it, and delete the `release_repo` line from your copy:

     ```sh
     scp "$HOST:/etc/zab-admin/admin.toml" ~/zab-admin/etc/admin.toml.server
     cp ~/zab-admin/etc/admin.toml.server ~/zab-admin/etc/admin.toml
     ${EDITOR:-nano} ~/zab-admin/etc/admin.toml   # delete the release_repo line
     ```

     Then run the staging block and this block again; the staging block's diff then shows only
     `-release_repo = …`, and this block ends `bot check: OK (<n> bots)` on the file as it was.
     That leaves the in-band upgrade off, and `deploy.sh` the way. Then `rm ~/zab-admin/etc/admin.toml.server`.
4. **The check, at once:** the running release's tag in `release_repo`, read on the server as the plan helper reads it.
   - **With a repository of your own,** push the tag there first. It prints `* [new tag] vX.Y.Z -> vX.Y.Z`, or `Everything up-to-date`:

     ```sh
     git -C ~/zab push "$RR" "refs/tags/$RUNNING"
     ```

     **With `RR` in the HTTPS form,** this push goes from your machine over HTTPS, so it needs a git credential there. The server's reads stay anonymous. Either:
     - let git use `gh`'s sign-in, as an account that may push to the repository, once before the push. It prints nothing:

       ```sh
       gh auth setup-git
       ```

     - or push to the repository's SSH address, with your own SSH key, while `RR` stays the HTTPS address the server reads:

       ```sh
       git -C ~/zab push git@github.com:<OWNER>/<REPO>.git "refs/tags/$RUNNING"
       ```

     Without either, a credential helper already set up on your machine may answer: macOS's keychain, or Git Credential Manager, which may open a browser. If it holds another account's token, the push fails with `Permission to <OWNER>/<REPO>.git denied to <user>`. With no helper, git asks for a user name and password, or fails with `could not read Username for 'https://github.com'`. GitHub refuses an account's password there: it takes a token, which `gh auth setup-git` supplies.
   - **With the public repository,** push nothing, ever, from `~/zab`: the tag there is the published one, and a push of `~/zab`'s would be rejected, as `already exists`, or, for a release not published yet, would put `~/zab`'s commit and its history on the public repository.

   Then the check. For the HTTPS form, anonymously, with no credential and no redirect:

   ```sh
   ssh "$HOST" "GIT_TERMINAL_PROMPT=0 git -c credential.helper= -c http.followRedirects=false ls-remote $RR refs/tags/$RUNNING"
   ```

   For the SSH form, as root, with the deploy key and GitHub's pinned host keys:

   ```sh
   ssh -t "$HOST" "sudo env GIT_SSH_COMMAND='ssh -F /dev/null -i /etc/zab-admin/secrets/release-key -o IdentitiesOnly=yes -o IdentityAgent=none -o UserKnownHostsFile=/opt/zab-admin/current/workshop/adminserver/github-known-hosts -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o BatchMode=yes' git ls-remote $RR refs/tags/$RUNNING"
   ```

   It prints one line, `<40 hex>	refs/tags/vX.Y.Z`. Otherwise:
   - `fatal: could not read Username for 'https://github.com': terminal prompts disabled` (HTTPS): the repository is private, or isn't there, which GitHub answers alike to an anonymous reader. A private one takes the SSH form;
   - `Permission denied (publickey)` (SSH): step 2 isn't done;
   - `ERROR: Repository not found.` (SSH): `RR` names another repository than the one step 2 added the key to;
   - `Host key verification failed.` (SSH): GitHub's host key changed (below);
   - nothing: the tag isn't there. With a repository of your own, push it. With the public repository, the running release isn't published there: *Onto the public repository's commits* (below) comes first.

   The plan shows the same faults, quoted: `git fetch said "…"`.

**Each release,** in the shell above, with `RR` and `RUNNING`. First the new release, its commit, and its own worktree, which step 5 and the fallbacks run from. The `grep` prints `version = "X.Y.Z"`, `$V` without its `v`. The fetch may print `[rejected]` lines and exit 1 for a public tag you signed again (§9), which is expected, so it is never chained:

```sh
V=<release>                     # vX.Y.Z, the new release
git -C ~/zab fetch origin --tags
C=<release-commit>              # its commit on main, the full 40-hex hash
git -C ~/zab show "$C:pyproject.toml" | grep '^version'   # version = "X.Y.Z", $V without its v
[ -d ~/zab-"$V" ] || git -C ~/zab worktree add --detach ~/zab-"$V" "$C"
```

**After `upgrade.py`** (the adminserver README), run from `~/zab-"$RUNNING"` for `V`, steps 1 and 2 are done, but for one push. It reviewed `C` as step 1 does, with the running release's `deploy.sh` and since the running release, and compared the review's SHA-256 with the one you gave it. It signed `V` in your clone and made `~/zab-"$V"`. It pushed `V` to your clone's origin at most:
- with `release_repo` that origin, nothing is left;
- with the public repository, push nothing, but its published tag must be there before step 4;
- with a repository of your own, step 2's last push, of both tags to `release_repo`, is still yours.

Then go on to step 3.

**The public repository's maintainer** runs it with `--publish` (#991). That run also exports the release from the private repository the public one is exported from, commits and signs its public tag, and pushes both tags: first the public `main` and the tag together (`git push --atomic`), then the private tag. It refuses before any push when something is wrong: the export, a tag that doesn't verify, a public `main` that moved, the identity, `gh`'s `workflow` scope, or a public clone that is the private repository or reaches its origin over SSH (when a `url.<base>.insteadOf` of your git configuration rewrites the repository's HTTPS address to SSH too, so that setting the clone's origin to it changes nothing, the refusal names that rule, #1040; with several such rules each run names the one git applies then, so change them until `git ls-remote --get-url <repository>` prints the HTTPS address). Before the export, it takes the dedicated key out of the agents it reaches, this terminal's and its own, with `ssh-add -d`, and checks with `ssh-add -l` that neither lists it, or stops: the export runs the release's offline suite as you, and keeping `SSH_AUTH_SOCK` out of its environment doesn't keep it from the agent's socket. The public tag then asks for the key's passphrase again, into the driver's own agent, which ends with the run. A stop in between leaves the key out (but a locked agent, which lists no key, keeps it through `ssh-add -d`, and has it again once unlocked), and a rerun whose private tag verifies asks for the key only for the public tag (#1040; a driver from before it keeps the key in the agent throughout). It also refuses before the review, unless the release's export is done already, when the Python 3.12 that uv gives the export's offline suite can't make a venv with pip, as Ubuntu 24.04's own can't without `python3-venv`: `sudo apt install python3-venv` (#1179; a driver from before it doesn't check). It also refuses a public clone whose origin fetches from or pushes to anything but the public repository that the release's own `pyproject.toml` names (`[project.urls] Repository`): `git push` sends the release to every push address, so there must be one. The fetch address must be the repository's HTTPS address, since the export fetches the clone with no SSH agent; that one push address may be it too, or, on github.com, its SSH form. Neither may hold a credential. The refusal prints `(another address: not shown)` for any other (#1177; a driver from before it doesn't check). It ends with the line of step 4, `!upgrade-server vX.Y.Z sha256=<SHA-256>`: steps 1 and 2 are done, and the published tag is there. A release whose running release has no `--publish` is signed by hand after the review, then published by its own driver, from `~/zab-"$V"`, with `--since "$RUNNING"`.

1. **Review it with the running release's `deploy.sh`,** since the running release. The server's plan reviews it so, and compares the SHA-256:

   ```sh
   ~/zab-"$RUNNING"/workshop/adminserver/deploy.sh --review "$C" --since "$RUNNING" --etc ~/zab-admin/etc --out ~/zab-admin
   ```

   Among its last lines: `  SHA-256 <hex>; release tree <hex> (<n> paths of workshop/adminserver/release-paths)`. The first hex is your `sha256=`. After it come the review's file, its `P` lines, and the tag commands, or `No tag command: …`. A review with another release's `deploy.sh`, or from another base, gives another SHA-256, which the server refuses: nothing is planned.
2. **Sign it, and push both tags to `release_repo`.** With the public repository as `release_repo`, sign and push nothing: both tags are the published ones, and the new release's must be there before step 4, or the plan refuses (`the fetch of … failed`). `C` may be the public commit or the commit the release was first tagged at, whose release paths, and so whose review, are the same. Otherwise, the review's last lines say which case you are in:
   - **`Sign it once reviewed, then verify it:`** (or `… then verify and push it:` from an older running release; a repository whose releases you tag yourself): run its `tag -s` and `tag -v` lines, but not its `push origin` line, chained or not: the push below takes both tags to `release_repo`.
   - **`No tag command: … already has a tag vX.Y.Z`,** with your own signature: the clone holds the public repository's tag, fetched above. Replace it with yours, in your clone, with these four lines together, as §9 does. Run the last three only if the first prints SECURITY.md's fingerprint and `No principal matched.` (§9 says what its other answers mean):

     ```sh
     git -C ~/zab tag -v "$V" 2>&1 >/dev/null       # Good "git" signature with ED25519 key SHA256:gTGOWot/…, No principal matched.
     git -C ~/zab tag -d "$V"
     git -C ~/zab tag -s "$V" -m "zab $V" "$C"
     git -C ~/zab tag -v "$V"                       # Good "git" signature for <email> with ED25519 key …
     ```
   - **`No tag command: …`, with the maintainer's signature** (SECURITY.md's line in your `allowed_signers`): sign nothing. `git -C ~/zab tag -v "$V"` prints `Good "git" signature for <SECURITY.md's address>`.

   Then, with a repository of your own (never the public one, above), and only once `tag -v` has printed the Good line, push both tags, chained behind `tag -v` again so that a tag that doesn't verify is never pushed. It prints `* [new tag] vX.Y.Z -> vX.Y.Z` for each tag not there yet:

   ```sh
   git -C ~/zab tag -v "$V" >/dev/null 2>&1 && git -C ~/zab push "$RR" "refs/tags/$V" "refs/tags/$RUNNING"
   ```

   **With `RR` in the HTTPS form,** this push needs the git credential of the setup's step 4 (`gh auth setup-git`). Or send it to the repository's SSH address instead, chained the same way, while the server keeps reading `RR` anonymously:

   ```sh
   git -C ~/zab tag -v "$V" >/dev/null 2>&1 && git -C ~/zab push git@github.com:<OWNER>/<REPO>.git "refs/tags/$V" "refs/tags/$RUNNING"
   ```
3. **The role's policy, before you send the command.** Has `render_policy.py` changed since the running release? Step 1's review has said so already, with no command of its own: its last lines list each privileged file that changed, one `    P <status> <path>` line each, and `render_policy.py` is privileged. A rerun of `upgrade.py` after its signature compares the SHA-256 again but shows no review: read the file table at the top of the review it saved instead, `~/zab-admin/upgrades/$V/zab-admin-$RUNNING..<the first 12 characters of $C>.review`, whose lines there read `P <status> <+n> <-n> text <path>`: look for one that starts with `P` and ends with `workshop/adminserver/render_policy.py`. The plan's `render_policy.py:` line says the same at step 4, but by then the plan's 10 minutes (ADMIN §2.4) are running, and an IAM change can take longer.
   - **No `P` line names `workshop/adminserver/render_policy.py`:** no IAM step. Go on to step 4, where the plan's line reads `render_policy.py: unchanged since <RUNNING>`.
   - **A `P` line names it** (`P M workshop/adminserver/render_policy.py`, or another status): the role's policy may change with the release, and the server never renders it, so do the rest of this step first. If a plan expires meanwhile, send `!upgrade-server` again once it is done.

   The server's `admin.toml` comes over SSH, so a deployer fetches it, with their key, after the SSH rule's refresh (the setup's first block). If the account owner is someone else, the deployer gives them the file. The account owner then renders it twice, with the running release's renderer, which made the policy in force, and with the new release's, and compares the two:

   ```sh
   scp "$HOST:/etc/zab-admin/admin.toml" ~/zab-admin/etc/admin.toml.server      # the deployer
   OLDP=~/zab-admin/policies.inforce; NEWP=~/zab-admin/policies.new; rm -rf "$OLDP" "$NEWP"
   python3 -I ~/zab-"$RUNNING"/workshop/adminserver/render_policy.py --config ~/zab-admin/etc/admin.toml.server --out-dir "$OLDP" >/dev/null &&
     python3 -I ~/zab-"$V"/workshop/adminserver/render_policy.py --config ~/zab-admin/etc/admin.toml.server --out-dir "$NEWP"
   diff -r "$OLDP" "$NEWP"
   ```

   The second render prints `…/zab-admin-N.json: <n> characters`, one line per file. The diff shows what the new renderer changes, which the release's CHANGELOG section (in the plan) explains.
   - **No diff:** nothing to apply. Run `rm -r "$OLDP" "$NEWP" ~/zab-admin/etc/admin.toml.server`, and go on to step 4.
   - **Otherwise,** read every file of `"$NEWP"` with §10's listing, against §10's checklist, then apply it with §6.5 step 3's blocks, on these `OLDP` and `NEWP`, with `$P`:
     1. its apply block (`upd() { …`), which ends `applied`, then the role's policy names;
     2. its check block, one line per policy, each `same`;
     3. its block for the `zab-admin-next-N` copies, which prints `zab-admin-next-N: detached and deleted` for each, then the new render's names;
     4. its last line, `rm -rf ~/zab-admin/policies && mv "$NEWP" ~/zab-admin/policies && rm -r "$OLDP"`.

     Then run `rm ~/zab-admin/etc/admin.toml.server`, and go on to step 4.
4. **In `#zab-admins`:** `!upgrade-server vX.Y.Z sha256=<the review's SHA-256>`.
   - Read the plan: both tags, by object, commit, signer and key; the SHA-256, the same as yours; its `render_policy.py:` line; the privileged diff. Then approve it, as its `render_policy.py:` line allows:
     - **`render_policy.py: unchanged since <RUNNING>`:** approve.
     - **`render_policy.py: CHANGED since <RUNNING>: …`:** approve only once step 3's IAM step is done. If it isn't, don't approve: do it, then send the command again.
     - **Anything else:** don't approve, and find out why first.

     No `!plans` round first (ADMIN §2.4 step 6, #989): the plan's notes name the plans in flight on every bot when it was made, and while any plan applies or is approved, a month-end run included, the approval is answered `busy: P-<n> is applying on <its bot>. …` and not recorded; send it again once that plan's result is posted, before this plan expires. A plan **Pending now** stays pending, but is stale once the bots run the new release: its organizers request it again.
   - The result says `the apply helper: vX.Y.Z is installed and current, with its fleet wheel (SHA-256 <hex>), and its units restarted, but the bots', which restart themselves into it`.
   - The bots then restart into it, and `!version` answers `zab vX.Y.Z+<commit> · …`.
5. **To compare the server's fleet wheel with your own build** (optional, over SSH): type the version when asked. It ends `zulip_agent_bridge-X.Y.Z-py3-none-any.whl is already there: SHA-256 <hex>.`, the result's SHA-256, or stops with `… is there with other content`, having changed nothing: the server's wheel is not your build. Where `!rollout vX.Y.Z all`'s plan then refuses the wheel, do what that line says (§11). Otherwise roll that version out to no VM until you know why the two differ:

   ```sh
   ~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin --wheel "$V"
   ```

**When `deploy.sh` is still the way.** The plan or the apply refuses each of these, all but the `/usr` case before anything changes. Each `deploy.sh` line here and below reaches the server over SSH: refresh the SSH rule first (the setup's first block).
- **A release the in-band path can't install:** a release without it, whose `deploy.sh` has no `--in-band` (the apply's first run, `--build-wheel`, fails, and nothing is installed). The same for a downgrade to one, which also needs `release_repo` out of `admin.toml` first, since its loader refuses the key: step 3's blocks, with the line deleted, and each diff showing only `-release_repo = …`. A downgrade to a release before 0.2.24 needs `files_host_url` out first, for the same reason: `!set-server files_host_url=none` in `#zab-admins`, approved (ADMIN §2.11). So does a downgrade to a release whose loader takes the key in its SSH form alone, with `release_repo` in the HTTPS form: its deploy would stop at its self-check (`release_repo: expected …`), before the switch. Delete the line, or change it to the SSH form after steps 1 and 2, with the same blocks. Then deploy it from your machine, with its own `deploy.sh` (§9's worktree); add `--downgrade` before `"$V"` for an older one, and for one before 0.2.27, make the read of *A release `deploy.sh` won't build again* first (#1464). It shows the review since the running release, asks `Type vX.Y.Z to deploy it to <host>, which runs vX.Y.Z:`, and ends with the units' restart:

  ```sh
  ~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin "$V"
  ```
- **A release whose upgrade writes `/usr`** (an `apt-get install`, which `deploy.sh` runs only at a bootstrap today). The apply helper's unit keeps `/usr` read-only, so the write fails. Before the switch, nothing changes; after it, see §13.1.
- **A signer removed from `allowed_signers`** (§17): the running release's tag, the review's base, no longer verifies. Deploy the next release from your machine with §17's step 9; in-band works again from there. If you take that step's public-repository alternative instead, signing the running release's tag again, `release_repo` still holds the old tag object. Push the new one with `git -C ~/zab push --force "$RR" "refs/tags/$RUNNING"` (with `RR` in the HTTPS form, after the setup's step 4 `gh auth setup-git`, or to the repository's SSH address instead); the server takes it, since its commit is the same.
- **GitHub's SSH host key rotated** (the SSH form): the pinned keys (`workshop/adminserver/github-known-hosts`) come from the running release, so the fetch is refused until a release with the new keys is deployed with `deploy.sh`.
- **A tag moved in `release_repo` to another commit:** a released tag never moves, so the server keeps the copy it took and refuses the moved one, every time. Ask its signer why. Once that is understood, either release under another version, or remove the server's copy: `ssh -t "$HOST" sudo git -C /var/lib/zab-admin-upgrade/repo.git tag -d vX.Y.Z`, which prints `Deleted tag 'vX.Y.Z' (was <hex>)`.

**The plans in flight, at a `deploy.sh` upgrade or downgrade** (ADMIN §2.4 step 6, #989). No `!plans` round first: the deploy checks itself, once the release is built and before anything is installed (for a release without the check, you run the running release's check yourself: the last bullet). Its output lists them under `The plans in flight on the bots:`, one line each, such as `P-41, applying on zab-test's bot (!rollout) for 3 min`, or says `No plan is in flight on the bots.`
- **A plan applying or approved,** a month-end run included: the deploy waits for it, up to 15 minutes (`--plan-wait MINUTES`, from 0 to 120), printing `Waiting for P-<n>, …` once a minute, and goes on once none is left. If one still is, it ends `deploy.sh: a plan is applying or approved, or state.db can't be read (above): nothing was deployed. …`: the server runs what it ran; run the same command again once that plan's result is posted.
- **A plan pending or being planned:** named, and the deploy goes on. The restart interrupts a plan being planned; a pending plan stays pending, but its approval afterwards finds it stale. Each is requested again.
- **A plan that is stuck** (its result never comes, and its workshop's approvals keep being answered `busy:`): add `--interrupt-plans "<why>"` before `"$V"`, letters, digits, spaces and `._,:;()#+=/@-` only. The deploy names the plans and goes on, and its record in `/opt/zab-admin/deploys.jsonl`, copied into the audit log, keeps the reason and the plans it cut: `unknown` when the check couldn't read them (`The plans check failed (above): going on, …`).
- **A Ctrl-C during the wait** takes effect only when the wait ends, at most `--plan-wait`'s minutes: the deploy then stops there, with nothing installed.
- **A `deploy.sh` that doesn't end after a Ctrl-C** (#1388): rarely, bash 5.2 (Ubuntu 24.04's) hangs when the Ctrl-C lands in the few instructions where it starts waiting for a command it just started, a bug of bash's that 5.3 fixes. No prompt comes back, and another Ctrl-C does nothing. The `bash … deploy.sh` that hangs uses a whole CPU; with its exit trap set, only SIGKILL ends it, and closing the terminal leaves it running. It is on your machine, or on the server, where its arguments begin with `--server`: from a terminal, the server half runs under `ssh -t`, so a Ctrl-C while it runs reaches it there. From another terminal, `ps -A -o pid,pcpu,etime,args | grep '[d]eploy\.sh'` (Linux and macOS alike), and for the server `ssh -t "$HOST" "ps -A -o pid,pcpu,etime,args | grep '[d]eploy\.sh'"`, list it, its `%CPU` climbing toward 100 from one listing to the next; `kill -9 <that PID>`, or `ssh -t "$HOST" sudo kill -9 <that PID>`. Its clean-up doesn't run then. On your machine, its temporary directory stays, and with `--with-wheel` no note says the wheel wasn't placed. At a bootstrap it holds a copy of the files of `--secrets`, in plaintext (a directory `mktemp -d` made, under `$TMPDIR` or `/tmp`): finding and removing it is not written yet (#1483). On the server, it is a server half killed outright: the bots' hold, where it had asked for one, lasts until its time (ADMIN §2.4 step 6), and a check meanwhile says `The bots hold every workshop's approvals for another check's restart, until <HH:MM:SS>Z: …`: run it again after that time. Before running the command again, ask what `current` names, which `!version` may not say yet, under the deploy lock, which waits for a rename the killed run had begun: `ssh -t "$HOST" sudo flock /run/zab-admin-deploy.lock readlink /opt/zab-admin/current`.
  - **The release before:** run the command again. A release of 0.2.27 or later takes the release as it is where the killed run had finished it (`Using the finished install of …`). Where the kill came inside its build, it refuses the release on the server, after the prompt (`… has no marker: …`), and removes nothing: stop there, and change nothing under `/opt/zab-admin` by hand. That version can't be deployed on this server until #1483; any other version can. An older release removes its tree and builds it again in place. That is safe here, since the only process of the cut run that can still run from it is its plans check, which imports nothing after its start (#1464). A downgrade to such a release comes after the read of *A release `deploy.sh` won't build again*, as its first run did.
  - **Nothing** (no `current` at all): a first bootstrap cut before its switch, which left `current` unmade.
    - For a release of 0.2.27 or later, run §11's command again. Where the kill came inside the build, it refuses the release and removes nothing: stop there, and bootstrap another release.
    - For an older release, whose build removes the release and builds it again in place, first `ssh "$HOST" pgrep -u zab-admin -a` must print nothing. Before a first bootstrap's switch no unit runs as `zab-admin`, so a line there is a child of the cut run: run the check again once it has ended.
    - That is not §11's *If it stops* before `current is …`, which runs the same command again: a run that stopped on an error has ended, and every step it started with it, where a run killed or cut by a signal may not have (#1422; #1458's review, round 4).
  - **The release you deployed, where the `bash` you ended was the server's and its arguments, in the `ps` line, held `--wheel`:** that was the wheel's own run, which `--with-wheel` makes once the deploy's has ended, so the release is deployed. Place the wheel with the command the run printed for it (`… paste:`), or, where it printed none, ``~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin --wheel "$V"``, with your command's `--repo` if it had one, which places the wheel and records it (`Placed …`), or says `… is already there` where the killed run had placed it. A release of 0.2.27 or later records the wheel before it places it, so a wheel it placed has its record. An earlier release's run killed between its rename and its record left the wheel without one: `… is already there` doesn't add it, and `!rollout` refuses the wheel, with the command that places and records it (§11).
  - **The release you deployed, otherwise:** the deploy may have been cut anywhere after its switch, in its record, its units' install or their restarts, one by one, which neither `current` nor `!version` tells apart, and the command again would stop at `… already runs …`.
    - **Stop there, and change nothing.** Don't go back to the release before while a unit may still run from it: a release before 0.2.27 removes its own tree and builds it again in place, under those units (#1464).
    - Nothing is exposed as it stands. Both releases were built whole and taken back by root before the switch, and nothing rebuilds either one.
    - What runs meanwhile:
      - Each unit runs the release it ran until its restart: the earlier one, where the cut came before its turn.
      - The bot's scripts start through `current`, so they are the deployed release's.
      - A unit that restarts on its own takes the deployed release, under the unit file installed: the earlier release's, where the cut came before the units' install.
      - The bot holds every approval only while the killed run's hold still stands, until that hold ends at its time. A run with `--interrupt-plans` takes none, nor does a deploy of a release before 0.2.27, nor one whose check met a bot before 0.2.27; and a run withdraws its hold once it has restarted the bot. Without a hold, the bot takes approvals as before, from the release it runs.
    - How it ends:
      - The next deploy from your machine restarts every unit onto its release. Make it before a workshop day.
      - Where the release before is 0.2.27 or later, that deploy can be the release before, now, followed by this release again. A release of 0.2.27 or later uses its finished install as it is and builds nothing; this release, where it is before 0.2.27, builds itself again in place, so its deploy comes after the read of *A release `deploy.sh` won't build again*. The first one's check refuses until the killed run's hold has ended.
      - The in-band upgrade ends it too, where `deploys.jsonl` names the running release's commit for it (this deploy's record, or an earlier deploy's of the same release). Every unit then restarts, the bot by itself once it has posted the result. Where `deploys.jsonl` doesn't, the in-band upgrade refuses (`… not the release the server runs`).
    - Where the cut came before this deploy's record, nothing here adds it: the next deploy's record names this release as the one it ran from, and this deploy's own record, with its `--interrupt-plans` reason and the plans it cut where it had them, stays missing from the audit log. The bot's next start still records each plan its restart cut as `interrupted`, as at any restart.
    - With `--with-wheel`, place the wheel as the branch above says.
    - Meanwhile, look without changing anything: the units' states, `ssh "$HOST" systemctl list-units --all --no-pager "'zab-*'"`.
  - **A first bootstrap cut after its switch** (`--bootstrap` again stops at `… already runs …: deploy without --bootstrap`): stop there. Don't take `current` away, and don't run §11 again over this release: it would restart the bot with no check where one runs, and install your `etc/` copies and secrets over the server's, which a `!set-server`, a `!new-workshop` or a secret replaced since may have changed. Nor start or restart a unit by hand, but with lines this run printed (§11's *If it was cut*).
    - Nothing is exposed as it stands: the release was built whole and taken back by root before the switch, and nothing rebuilds it. No earlier release ran on this server.
    - What runs meanwhile: the IMDS rule, started before the build; Caddy, as its package started it, until its turn; and the units this run's restart had reached, in its order (Caddy where `admin.toml` has a console host, the starter's and the archive check's sockets, the four path units, the bot, the collector, the console, the waker), from this release and under its unit files, which a bootstrap installs before its build. The unit it was at when cut may be enabled and not started, and one that failed to start may be among them. Before the bot's turn, no bot runs, so nothing writes a request to those sockets and path units, and no command is taken. From its turn on, the bot may run, and where it does, it takes commands and approvals with no hold, as after any bootstrap.
    - How it ends (until one of these can run, the server stays so):
      - the next deploy from your machine of a release later than this one, without `--bootstrap`: `~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin "$V"`, with `V` that release, from its own worktree (§9). It builds that release at its own path. Its check asks the bot to hold where one runs, as at any upgrade, and passes at once where none does (`No bot holds state.db …`). It records that release as from this one, and restarts every unit onto it, starting those that never ran;
      - or #1483's finish, where this release's own `deploy.sh` has one: no release has one yet.
    - Where the cut came before the record, nothing here adds it: the next deploy's record names this release as the one it ran from, and this bootstrap's own record stays missing from the audit log.
    - On your machine, seal `~/zab-admin/secrets` now, with §14's block and `D=~/zab-admin`, not after the wheel as §11 does: the server has held the secrets since before its switch, the next deploy takes none (`--secrets` goes with `--bootstrap` alone), and §14's *Open it* gives them back for anything that does. §11's *Then seal* is then done.
    - Meanwhile, look without changing anything: `current` under the deploy lock, as above, and the units' states, `ssh "$HOST" systemctl list-units --all --no-pager "'zab-*'"`, the pattern quoted for the server's shell too (#1422; #1458's review, B1, and rounds 3 and 4; #1462).
    - **A bootstrap that finished and lost only its last lines** (a dropped connection at its end, say): where you have no lines of this run's to run, as when the connection dropped, and ran none by hand, read every unit of zab its restart starts, whether it runs and whether it is enabled, and the IMDS rule, the first command under the deploy lock, which waits for any child of the cut run that still holds it:

      ```sh
      ssh -t "$HOST" sudo flock /run/zab-admin-deploy.lock systemctl is-active zab-admin-imds.service zab-admin-starter.socket zab-archive-check.socket zab-admin-config.path zab-admin-upgrade-plan.path zab-admin-upgrade.path zab-admin-restart.path zab-admin-bot.service zab-admin-collector.service zab-console.service zab-waker.service
      ssh "$HOST" systemctl is-enabled zab-admin-imds.service zab-admin-starter.socket zab-archive-check.socket zab-admin-config.path zab-admin-upgrade-plan.path zab-admin-upgrade.path zab-admin-restart.path zab-admin-bot.service zab-admin-collector.service zab-console.service zab-waker.service
      ssh -t "$HOST" "sudo nft list table inet zab_imds >/dev/null && echo imds rule"
      ```

      It finished only where all of these hold: `current` names this release (above); the first command prints eleven lines, each `active`; the second, eleven, each `enabled`; and the third, `imds rule`. At a first bootstrap nothing but its restart enables the ten units after the IMDS rule, so the waker's `enabled` says that the restart reached the waker, its last unit, after the record and the units' install; and every unit of zab runs, enabled, with the IMDS rule loaded, the run's own last check: the bootstrap finished, Caddy aside. Caddy is left to §12, whose first line and `curl` tell whether it serves the console. Go on with §11 from *Then place the fleet wheel*. Anything else means stop there, as above: a line other than `active` or `enabled` (`inactive`, `failed`, `activating`, `disabled`, …), fewer lines, no `imds rule`, or `current` naming anything but this release. `active` alone would not do: the bot's unit starts the archive check's socket, and the waker's the starter's (`Wants=`), even where this run failed to enable that socket, and §12 checks only that they run. A bot that fails at its start, which systemd starts again every 5 seconds, can read `active` for a moment, as after a bootstrap that ended: §12's checks then find it.
- **A release without the check, a downgrade's target among them** (0.2.20 and older): it runs its own server half, which has none. So run the running release's check yourself, just before the deploy. Such a target is before 0.2.27 too: make the read of *A release `deploy.sh` won't build again* first. It waits until no plan applies or is approved, on any bot, 15 minutes at most, as a deploy's does, then 20 s, and checks again; each prints `No plan is in flight on the bots.`, names the plans pending or being planned, or, with the bot down, `No bot holds state.db …`; `Still applying or approved after the wait: P-<n>.` means wait for that plan's result, then run it again:

  ```sh
  ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --wait 900 >/dev/null && sleep 20 &&
    sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --wait 0 >/dev/null"
  ```

  Nothing holds the plans from there: one approved before the target's server half restarts the bots, during its build too (a few minutes), is interrupted if it still applies, or is approved, when they stop, and its next start says so (``⏹ P-<n> was interrupted by a restart of the bots: …``). That is unavoidable for such a target, whose server half has no check of its own. From a running release of 0.2.20 or older, which has none either, the command stops at once with `No module named zab.admin.inflight`: neither side has a check, and the deploy restarts the bots whatever they apply. What `deploy.sh` says depends on whose it is. This release's, or a later one's, says so before its prompt, `Note: vX.Y.Z has no check of the plans in flight (#989): …`, and refuses `--plan-wait` and `--interrupt-plans` for it. The target's own, as the rollback in *After an applied upgrade* and the downgrade in *When `deploy.sh` is still the way* run it, says nothing, and refuses the two options as `unknown option`.

**A release `deploy.sh` won't build again** (#1464). A release built on the server once is used as it is, never built again: a unit, a root helper or a cut run's child may still import from it, by its real path, after `current` has moved. So `deploy.sh` refuses these: the first from your machine before its review and prompt (and in the upgrade's plan, before an approval), the others on the server, as its build begins, after the prompt:
- **The same version at another commit:** `vX.Y.Z is built on <host> from <commit>, not <commit>: …`. Deploy it from a clone whose tag names the server's commit, the one the refusal gives: `~/zab`'s, where the server took the release from there; a clone of the public repository, checked as step 2 of *Onto the public repository's commits* checks one, where it took the release in-band from there. The release stays at that commit on this server: taking the other commit in its place needs its removal, which nothing here does (#1483).
- **A release no marker vouches for** (`… has no marker: a build cut before its end, or a tree an older deploy.sh built, …`): a deploy killed inside its build, or a tree an older `deploy.sh` built, which a unit may still run from. **A marker that doesn't read as one** (`… does not read as …`), **a release that isn't root's whole** (`… is not root's alone, …`), **or a marker whose tree is gone** (`… names a release that isn't here: …`). Stop there, and change nothing under `/opt/zab-admin` by hand. A unit, a root helper or a cut run's child may run from that tree, and a tree removed and built again at its path is #1464's hazard. Nothing is exposed meanwhile. That version can't be deployed on this server until #1483; another version can.

**A downgrade to a release before 0.2.27**, whose own `deploy.sh` removes its release and builds it again in place, comes only where nothing can run from that release. Just before you answer its prompt, read:

```sh
ssh "$HOST" 'stat -c %Z /opt/zab-admin/current; systemctl show --timestamp=unix -p Id,ActiveState,ExecMainStartTimestamp zab-admin-bot.service zab-admin-collector.service zab-console.service zab-waker.service zab-admin-starter.service zab-admin-config.service zab-admin-upgrade-plan.service zab-admin-upgrade.service'
```

Go on only where all three of these hold:
- each of the last three units says `ActiveState=inactive` or `ActiveState=failed`;
- each of the first five that says anything else started after the first line's time: its `ExecMainStartTimestamp=@<seconds>` is larger;
- no command you or another organizer started on the server through `/opt/zab-admin/current` before that time still runs.

Otherwise, answer the prompt with anything else, and nothing is deployed. Then wait for the helper to end, or finish the deploy that moved `current`: by the lines it printed, or, after a kill, as *How it ends* says in the bullet *A `deploy.sh` that doesn't end after a Ctrl-C* (above). Between the read and the deploy, nothing can start from that release unless another deploy makes it current: run no other deploy then.

**After an applied upgrade:**
- **The bots don't come back:** `!version` has no answer minutes after the result. The release is current, but its bot doesn't run:

  ```sh
  ssh "$HOST" systemctl status zab-admin-bot.service --no-pager | head -5   # failed, or activating again and again
  ```

  Go back to the earlier release, with its own `deploy.sh`, from your machine. If the earlier release has no in-band upgrade, or takes only the SSH form while `release_repo` is in the HTTPS form, change `admin.toml` first (above). So too if it is older than 0.2.24 and `admin.toml` has `files_host_url`: with the bots down, `!set-server` can't remove it, so step 3's blocks do, with the line deleted, each diff showing only `-files_host_url = …`. This is the only way back: `!upgrade-server` only goes forward, and refuses `downgrade`. The command depends on where the server took the earlier release from. First read the commit the server built it from, and whether `~/zab`'s tag names it:

  ```sh
  V=<the earlier release>          # vX.Y.Z, the one the server ran before
  C=$(ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' |
    grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\"version\":\"$V\"" | tail -n 1 |
    sed -n 's/.*"commit":"\([0-9a-f]*\)".*/\1/p' | grep -xE '[0-9a-f]{40}([0-9a-f]{24})?')
  if [ -z "$C" ]; then echo "no record of $V"; elif [ "$(git -C ~/zab rev-parse --verify --quiet "refs/tags/$V^{commit}")" = "$C" ]; then echo "~/zab's $V: $C"; else echo "not ~/zab's $V: $C"; fi
  ```

  `C` is the commit of the last whole record of a bootstrap or an upgrade to `$V` in the server's `deploys.jsonl`. On every line `deploy.sh` writes, a cut one included, it is read as `deploy.sh` and the server read it: a carriage return ends a line as a newline does, a line that isn't one whole record, such as one an append cut short, is skipped, and the whole record before it counts. A line no `deploy.sh` writes, one edited by hand, can read otherwise: a record with a blank after its closing `}` is skipped, so the record before it counts, and one that ends `,}` is taken, where the server's readers take the other. Either way `C` is a commit a record names for `$V`, and for a release of 0.2.27 or later every bootstrap or upgrade record of `$V` names the same one while its marker stands (#1464). The last line prints one of three lines:
  - **`~/zab's vX.Y.Z: <commit>`.** The server built `$V` from `~/zab`'s commit. Deploy it from `~/zab`'s worktree of `$V`, whose `deploy.sh` runs on your machine before it checks anything. So check `~/zab`'s tag by hand first, as §6.5 does. The line prints `Good "git" signature for <signer> with ED25519 key SHA256:…`, from `git verify-tag`'s verdict alone, never from the tag's own text:

    ```sh
    G=$(git -C ~/zab verify-tag "$V" 2>&1 >/dev/null) && [ "$(git -C ~/zab for-each-ref --format='%(tag)' "refs/tags/$V")" = "$V" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '   # Good "git" signature for …; nothing: stop
    ```

    Where it prints nothing, stop, and deploy nothing: no key of your `allowed_signers` signed `~/zab`'s tag `$V`, and `git -C ~/zab tag -v "$V"` says whose it is (§9); or its `tag` line, in `git -C ~/zab tag -v "$V"`, names another release: a ref renamed, signed but not `$V` (SECURITY.md). Otherwise:

    ```sh
    [ -d ~/zab-"$V" ] || git -C ~/zab worktree add --detach ~/zab-"$V" "$V"
    [ "$(git -C ~/zab-"$V" rev-parse HEAD)" = "$(git -C ~/zab rev-parse "$V^{commit}")" ] && ~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin --downgrade "$V"
    ```

    The last line runs `deploy.sh` only from a worktree at the tag's commit. Where it prints nothing, `~/zab-"$V"` is at another commit, such as a worktree made before the tag was replaced: `git -C ~/zab worktree remove ~/zab-"$V"` (it refuses one with changes), then the block again.

  - **`not ~/zab's vX.Y.Z: <commit>`.** The server built `$V` from another commit: the public repository's, where it took `$V` in-band from there, or by *Onto the public repository's commits*. A release of 0.2.27 or later refuses `~/zab`'s commit before its prompt (`vX.Y.Z is built on <host> from <commit>, not <commit>: …`, #1464). An earlier one builds it, and the in-band upgrade then refuses (`… not the release the server runs`). So deploy the published commit with `~/zab`'s own `deploy.sh` of `$V`, and a bare clone of the public repository as the repository it deploys from (`--repo`). Nothing in that clone is checked out or run. `deploy.sh` reads its tags by their full names and checks them as it checks every tag: signed by a key of your `allowed_signers`, and, for a release of 0.2.27 or later, at the commit the server built. `~/zab`'s tag, whose `deploy.sh` runs before any of that, is checked by hand first, as in the first case:

    ```sh
    G=$(git -C ~/zab verify-tag "$V" 2>&1 >/dev/null) && [ "$(git -C ~/zab for-each-ref --format='%(tag)' "refs/tags/$V")" = "$V" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '   # Good "git" signature for …; nothing: stop
    ```

    Where it prints nothing, stop, and deploy nothing, unless `git -C ~/zab tag -v "$V"` says `error: tag 'vX.Y.Z' not found.`: `~/zab` has no tag `$V` yet, so run `git -C ~/zab fetch -q origin --tags`, then the check again. Where it says `No principal matched.`, your `allowed_signers` holds no key that signed it, as the first refusal below says. Where its `tag` line, in `git -C ~/zab tag -v "$V"`, names another release, it is a ref renamed, signed but not `$V` (SECURITY.md). Once it prints the Good line:

    ```sh
    PUBLIC=<the public zab repository's clone URL>   # README.md's install line gives it
    P=$(mktemp -d "$HOME/zab-rollback-$V.XXXXXX") && git clone -q --bare "$PUBLIC" "$P"
    [ -d ~/zab-"$V" ] || git -C ~/zab worktree add --detach ~/zab-"$V" "$V"
    [ "$(git -C ~/zab-"$V" rev-parse HEAD)" = "$(git -C ~/zab rev-parse "$V^{commit}")" ] && ~/zab-"$V"/workshop/adminserver/deploy.sh --repo "$P" --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin --downgrade "$V"
    ```

    Its last line runs `deploy.sh` only from a worktree at the tag's commit, as in the first case. Where something stops before the review:
    - `vX.Y.Z: not signed by a key in …`, naming `$V` or the running release: your `allowed_signers` holds no key that signed that published tag. Where the server's holds one, your copy is stale: §15 step 6's block compares the two. Then the block's last line again.
    - `vX.Y.Z: no such tag (a branch is never deployed)`, naming the running release: the clone lacks the running release's tag, the review's base. Take it from `~/zab`, as step 2 of *Onto the public repository's commits* does, then the block's last line again: `R=$(ssh "$HOST" readlink /opt/zab-admin/current) && R=${R##*/} && git -C "$P" -c maintenance.auto=false fetch -q --no-tags ~/zab "+refs/tags/$R:refs/tags/$R"`.
    - Any other refusal that names `$V` (`… no such tag …`, `… not signed with an SSH key`, `… is built on <host> from …`, among others): the published `$V` is not the server's, which came from neither clone (below).
  - **`no record of vX.Y.Z`.** The connection failed, or no whole record of `$V` is in the file. Run the block again once `ssh "$HOST" true` succeeds. If it still prints this line:
    - for a release of 0.2.27 or later, its marker names the commit: run `C=$(ssh "$HOST" cat /opt/zab-admin/built/"$V") && C=${C%% *}`, then the block's last line again;
    - for an earlier release, which has no marker, as *From neither clone* says.

  **From neither clone.**
  - A release of 0.2.27 or later takes `$V` only at `$C`. Deploy it from the clone whose tag `$V` names `$C`. Who deployed it is the `"deployer"` of the record that `ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' | grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\"commit\":\"$C\"" | tail -n 1` prints. Or go back to another earlier release, with these lines and that release as `V`.
  - An earlier release takes any signed commit. Deploy it as either case does. From `~/zab`'s commit, on a server whose `release_repo` is the public repository, the in-band upgrade then refuses until *Onto the public repository's commits* has been done again.

  **What either case's `deploy.sh` prints.**
  - It is `~/zab`'s `deploy.sh` of `$V`. In the second case, that is the published one byte for byte: the export removes files and changes none. So it prints no `Note: this deploy.sh is not vX.Y.Z's …`.
  - It shows the review back to the earlier release, then asks `Type vX.Y.Z to deploy it to <host>, which runs vX.Y.Z:`. For a release before 0.2.27, make the read of *A release `deploy.sh` won't build again* just before you answer.
  - On the server, a release of 0.2.27 or later says `Using the finished install of vX.Y.Z, <commit>, as it is: a release once built is never built again (#1464).` An earlier one says `Removing the earlier, unused install of vX.Y.Z.`, then builds it again at the commit deployed. Each ends with the units' restart.
  - A release of 0.2.24 to 0.2.26 reads the settings on record by its own rule (before #1559): there a value that a later release's plan called **Not passed on** is the workshop's, and a rollout of `all` that gave every row the default clears one. So on such a server send `!status all` to each workshop's bot, and read `**A spare gets**`, before an `!adopt-spare`.
- **The bot restarted while the apply ran** (a crash, or a `systemctl restart`): the plan's result never comes, since a restarted bot resumes no plan. The bot, started before `current` moved, may run the old release while `current` names the new one; `--in-band` doesn't restart it. Wait for the apply to end, read its outcome, and restart the bot. The bot may still run the release before the upgrade. If that release is from before #1298 (the upgrade that brings it), the block's check finds no hold and checks once, with no pause for a plan that just ended to post its result and make its backup. For that upgrade, run the block with ADMIN's older form (§2.4 step 6, *A restart by hand*) in place of its first line:

  ```sh
  ssh "$HOST" systemctl is-active zab-admin-upgrade.service              # inactive or failed: it has ended (activating: wait)
  ssh "$HOST" cat /var/lib/zab-admin-upgrade/results/P-<n>.apply.json    # its "message", and "current"
  ssh "$HOST" readlink /opt/zab-admin/current                            # /opt/zab-admin/releases/vX.Y.Z
  ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --hold --wait 900 >/dev/null &&
    sudo systemctl restart zab-admin-bot.service"
  ```

  The restart first holds every workshop's approvals, and waits until nothing is under way, a plan's result and backup included (`--hold`, ADMIN §2.4 step 6, *A restart by hand*). `!version` then answers from `current`'s release.

**Onto the public repository's commits** (#958). A server whose running release was deployed from another repository's commit than `release_repo`'s, such as the clone the release was first tagged in, can't take an in-band upgrade: the plan refuses the running release's tag where `release_repo` has one at another commit than `deploys.jsonl`'s (`… is <commit> in release_repo, but <commit> in /opt/zab-admin/deploys.jsonl`), and its fetch where it has none (`the fetch of … failed`). Its next release is deployed by hand, from the published release's commit. The public repository has no tag of the running release, or one at another commit, so the review's base comes from the clone it was deployed from, `~/zab`, into a clone of the public repository made for this deploy and never pushed from. With `RUNNING`, `V` and `C` as for *Each release*, above. `C` is the release's commit in `~/zab`, its full 40-hex id, which step 2 fetches by: `git -C ~/zab rev-parse "$V^{commit}"` prints it once the release is tagged there. A short hash stops step 2's fetch (`couldn't find remote ref`), and a tag's name step 3's comparison:

1. **Review it in `~/zab`,** with the running release's `deploy.sh`, as step 1 of *Each release*. Note its `SHA-256 <hex>; release tree <hex>` line.
2. **The deploy clone,** once `V` is published, with the running release's tag and `C` fetched in from `~/zab`. The clone has no setting of its own, so the signatures are checked against your `allowed_signers` (§2.3) by name. Each of the last two lines prints one line, `Good "git" signature for <signer> with ED25519 key SHA256:…`: the published `V`'s, then the running release's tag's. Each line prints it from `git verify-tag`'s verdict alone, where that passes and the tag object's own `tag` field is the release's name, never from the tag's own text. A line that prints nothing is a tag that no key of your `allowed_signers` signed (unsigned, or another key's), or a ref renamed, signed but not that release (SECURITY.md): stop.

   ```sh
   PUBLIC=<the public zab repository's clone URL>   # README.md's install line gives it
   git clone -q "$PUBLIC" ~/zab-deploy-"$V"
   git -C ~/zab-deploy-"$V" remote remove origin
   git -C ~/zab-deploy-"$V" -c maintenance.auto=false fetch -q --no-tags ~/zab "+refs/tags/$RUNNING:refs/tags/$RUNNING" "+$C:refs/private/C"
   S="$HOME/zab-admin/etc/allowed_signers"
   G=$(git -C ~/zab-deploy-"$V" -c gpg.ssh.allowedSignersFile="$S" verify-tag "$V" 2>&1 >/dev/null) && [ "$(git -C ~/zab-deploy-"$V" for-each-ref --format='%(tag)' "refs/tags/$V")" = "$V" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '
   G=$(git -C ~/zab-deploy-"$V" -c gpg.ssh.allowedSignersFile="$S" verify-tag "$RUNNING" 2>&1 >/dev/null) && [ "$(git -C ~/zab-deploy-"$V" for-each-ref --format='%(tag)' "refs/tags/$RUNNING")" = "$RUNNING" ] && printf '%s\n' "$G" | grep '^Good "git" signature for '
   ```

   The clone has no remote, so nothing can be pushed from it, and `~/zab`'s history reaches only it: the bundle `deploy.sh` sends the server holds the published tag and the public history alone. The fetch starts no git maintenance (`-c maintenance.auto=false`, as `deploy.sh`'s own fetch on the server): from git 2.54 on, that maintenance would go on writing in the clone in the background while you check it and deploy from it: a commit-graph of the history it fetched, and a repack when neither of the two packs holds twice as many objects as the other.
3. **The published `V` is `C`, less files the server never uses.** The review's SHA-256 covers the release paths alone. The fleet wheel `--with-wheel` builds also takes the rest of `src/zab`, `README.md`, `LICENSE` and `.gitignore`, which no review shows. So check, before the deploy, that the published commit names `C` as its source, and that its tree is `C`'s with files removed and nothing added or changed, none of them a file the server installs or builds from:

   ```sh
   git -C ~/zab-deploy-"$V" log -1 --format=%B "$V^{commit}" | grep '^Exported-from: '
   git -C ~/zab-deploy-"$V" rev-parse --verify refs/private/C
   D=$(git -C ~/zab-deploy-"$V" -c core.quotePath=false diff --no-renames --name-status refs/private/C "$V") && { printf '%s' "$D" | grep -v '^D' || echo 'only removals'; }
   R=$(git -C ~/zab-deploy-"$V" -c core.quotePath=false diff --no-renames --name-only --diff-filter=D refs/private/C "$V") && { printf '%s' "$R" | grep -E '^"?(src/|workshop/|pyproject\.toml$|uv\.lock$|build-constraints\.txt$|README\.md$|LICENSE$|\.gitignore$)' || echo 'nothing installed removed'; }
   ```

   It prints `Exported-from: <hex>`, then the same `<hex>`, then `only removals`, then `nothing installed removed`. Anything else, such as another hash, an `M` or `A` line, a path under `src/`, or an error of git's: stop, and deploy nothing. Each `diff` is read whole before it is judged, so a failed one prints neither success line; a path git still quotes (one with `"`, `\` or a control character) keeps its prefix right after the quote. Every byte the deploy installs or builds is then `C`'s.
4. **Deploy the published commit,** with the review's SHA-256 (§11's deploy, from the deploy clone):

   ```sh
   ~/zab-"$V"/workshop/adminserver/deploy.sh --repo ~/zab-deploy-"$V" --host "$HOST" --etc ~/zab-admin/etc --out ~/zab-admin --expect-diff-sha256 <the review's SHA-256> --with-wheel "$V"
   ```

   Before its prompt it prints `It is the diff you reviewed (--expect-diff-sha256)` and the same `SHA-256 <hex>; release tree <hex>` line as step 1. The reviewed diff is of the release paths' files alone, never of commits, so the same SHA-256 from the running release's commit to the published one shows that the published release paths are the ones you reviewed, byte for byte. It says nothing of the fleet wheel's other inputs, which step 3 checked. Any other diff stops it before the prompt, with nothing deployed: `this deploy's diff has SHA-256 <hex>, not <hex>, the one you reviewed`. Without step 2's base tag it stops with `<RUNNING>: no such tag`. Type the version when asked. It ends as §11's deploy does.
5. **The record:** `ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' | grep "\"event\":\"upgrade\",\"version\":\"$V\"" | tail -n 1`, the deploy's own record (the file's last line is the fleet wheel's, which `--with-wheel` writes after it, with no `base`), names `V` and the published commit, the one `git -C ~/zab-deploy-"$V" rev-parse "$V^{commit}"` prints. From here on the release runs from the public repository's commits, and *Each release* applies, in-band.

## 14. Secrets between uses

After §11, `~/zab-admin/secrets` is needed again only to replace a secret on the running server (§16) or to bootstrap a new server (§13.1). Between uses, neither machine of yours keeps it in plaintext: it is one `age` bundle, `~/zab-admin/secrets.tar.age`, encrypted to `backup_recipients`, the deployers' keys (§8.2). So the dedicated key and its passphrase open it, as they open the backups, and so does each other deployer's.

**Seal it** with this block: right after §11, with `D=~/zab-admin`; and after a change to an opened bundle (§16, §17) or to `backup_recipients`, with `D="$S"`. `D` is the directory that holds `secrets/`. Run it on its own: it asks for the key's passphrase once, to check the new bundle.

```sh
D=<the directory that holds secrets/: ~/zab-admin after §11, or "$S">
( set -o pipefail; umask 077
  COPYFILE_DISABLE=1 tar -C "$D" -cf - secrets | age -R ~/zab-admin/etc/backup_recipients > ~/zab-admin/secrets.tar.age.new &&
  diff <(age -d -i ~/.ssh/zab-deployer ~/zab-admin/secrets.tar.age.new | tar -tf - | sed 's|/$||' | sort) \
       <(cd "$D" && find secrets | sort) &&
  mv ~/zab-admin/secrets.tar.age.new ~/zab-admin/secrets.tar.age && rm -r "$D/secrets" && echo sealed )
```

It seals into `secrets.tar.age.new`, under `pipefail`, so a failed `tar` or `age` (a bad `backup_recipients`, a full disk) stops it; opens that file with your key, here the dedicated key, and compares its listing with `secrets/`; and only then replaces the bundle and removes the plaintext. It ends `sealed`. Anything else, a `diff` or an error, leaves the old bundle and `secrets/` as they were: fix the cause, and run it again. (`COPYFILE_DISABLE=1` keeps macOS's `tar` from adding `._` files.) After §11, `secrets/` holds §8.1's files, so the bundle lists:

```text
secrets/
secrets/bots/
secrets/bots/<WS>.zuliprc
secrets/github-token
secrets/global.zuliprc
secrets/provisioner.zuliprc
```

`age -d -i ~/.ssh/zab-deployer ~/zab-admin/secrets.tar.age | tar -tf - | sort` lists it again at any time. On an SSD, `rm` can't overwrite what a file held: keep the machine's disk encrypted (FileVault, LUKS), which covers what it leaves. Never copy the bundle into a synced folder: it is safe only while every key of `backup_recipients` is.

**Open it** to a temporary directory, for one use (it asks for the passphrase):

```sh
S=$(mktemp -d) && age -d -i ~/.ssh/zab-deployer ~/zab-admin/secrets.tar.age | tar -C "$S" -xf - && echo "$S"
ls -l "$S/secrets"                     # -rw------- each, and bots/
```

Use `"$S/secrets"`: §16's file, or `deploy.sh`'s `--secrets "$S/secrets"` for a new server's `--bootstrap`. Then, if you changed nothing, `rm -r "$S"`. If you changed a file, seal it with the block above and `D="$S"`, then `rmdir "$S"`, which removes the directory only once the block has emptied it.

**When `backup_recipients` changes** (a deployer added, or a key replaced), open the bundle and seal it again with `D="$S"`: the block encrypts to the new file. After a key replacement, open it with the old key, as §17's step 6 does. A copy sealed to the old recipients stays readable to them: delete every such copy.

## 15. A second deployer machine

For your second machine (a laptop beside a desktop), or one that replaces a lost machine: what it needs once, after which it deploys and checks as the first does. It is the same deployer, with the same key: one key, one passphrase (§2.1). A second *deployer*, a person, makes a key of their own instead (§2.1), which the server's `allowed_signers`, `backup_recipients` and `authorized_keys` then also list (§17's commands install those files).

**The server is the source of truth** for the `etc/` files: `!new-workshop`, `!set-workshop` and `!set-server` change `admin.toml` there, and an upgrade installs none of yours. So this machine fetches them from the server (step 6), never from the first machine, and so does any machine before it edits or deploys.

1. **Tools:** §1's step 1.
2. **The dedicated key,** the first machine's own files, `~/.ssh/zab-deployer` and `~/.ssh/zab-deployer.pub`, copied over a channel of your own: `scp` between your two machines, or a USB stick you keep. Never a synced folder, a chat or an e-mail: the private file is encrypted with the passphrase, which slows a thief, no more. Then, on this machine:

   ```sh
   chmod 700 ~/.ssh && chmod 600 ~/.ssh/zab-deployer && chmod 644 ~/.ssh/zab-deployer.pub
   ls -l ~/.ssh/zab-deployer ~/.ssh/zab-deployer.pub   # -rw------- … zab-deployer, then -rw-r--r-- … zab-deployer.pub
   ssh-keygen -l -f ~/.ssh/zab-deployer.pub            # the first machine's line: 256 SHA256:… zab-deployer (ED25519)
   ```

   Then §2.1's two agent lines. The `ssh-add` asks for the passphrase, from your password manager, and `ssh-add -l` must print the same `SHA256:…` as the `.pub`: that proves the private file is the key.
3. **§0's variables and the AWS profile.** Set §0's block. Make the profile `$P` with `aws configure --profile "$P"`; or, where the account uses IAM Identity Center, `aws configure sso --profile "$P"`, then `aws sso login --profile "$P"` before each session, so that no long-lived key sits on the machine. Check it:

   ```sh
   aws sts get-caller-identity --profile "$P" --query Account --output text   # <acct>
   ```
4. **The clone and the admin directory:** §1's steps 2 and 3.
5. **SSH to the server, its host key pinned.** Copy §3.6's `~/.ssh/config` entry from the first machine, above any `Host *` block, and run §3.6's `ssh -G` check. Refresh the SSH rule from here (§3.1): it admits one address, so refresh it again from the first machine when you go back to it. On the first machine, read the fingerprint it pinned:

   ```sh
   ssh-keygen -l -F <the Elastic IP>      # on the first machine: … ED25519 SHA256:…
   ```

   Then connect from this machine once, asking (a line of its own), and accept the key only if its `ED25519` fingerprint is that one:

   ```sh
   ssh -o StrictHostKeyChecking=ask "$HOST" 'hostname; sudo -n true && echo sudo ok'   # …, then sudo ok
   ssh-keygen -l -F <the Elastic IP>      # here too now: the same ED25519 line
   ```
6. **The server's `etc/` files,** fetched into a new directory, compared with this machine's (none the first time: `Only in …` for each), then put in place, the old ones kept as `etc.old`. The server holds them as root's 0644 files, which `ubuntu` reads:

   ```sh
   T=$(mktemp -d)
   ssh "$HOST" tar -C /etc/zab-admin -cf - admin.toml allowed_signers backup_recipients break-glass | tar -C "$T" -xf -
   ls "$T" "$T/break-glass"               # admin.toml allowed_signers backup_recipients break-glass, then the .pub files
   diff -ru ~/zab-admin/etc "$T"
   rm -rf ~/zab-admin/etc.old && { [ ! -d ~/zab-admin/etc ] || mv ~/zab-admin/etc ~/zab-admin/etc.old; } && mv "$T" ~/zab-admin/etc
   ```

   On a machine whose copy is stale, the `diff` shows what changed on the server, such as `+` entries from `!new-workshop`, an `ami` or `gifts_step` line `!set-workshop` changed, or a `files_host_url` line `!set-server` wrote. A `-` line is something only your copy had: find out why before you drop it. Run this block on either machine before you edit `admin.toml` (§6.5) or deploy: `deploy.sh` shows the server's differences from your copy at every upgrade (`The server's admin.toml differs from …`), and installs nothing of them.
7. **Signing.** §2.3's three `git config` lines, now that `allowed_signers` is here, then a release's tag:

   ```sh
   git -C ~/zab tag -v "$(ssh "$HOST" readlink /opt/zab-admin/current | sed 's|.*/||')"   # Good "git" signature for <email> …
   ```

   From the public repository, this clone has the public tag instead, and the check prints the maintainer's signature, `Good "git" signature with ED25519 key SHA256:gTGOWot/…`, then `No principal matched.` (§9; with SECURITY.md's line in your `allowed_signers`, it prints `Good "git" signature for <the maintainer's address> …`, and this machine signs nothing). Sign that release here too, on the commit the server runs, which its deploy record names (`/opt/zab-admin/deploys.jsonl`, root's 0644 file), never on whatever the public tag names today. The last line prints `same commit` only when this clone's tag names that commit:

   ```sh
   V=$(ssh "$HOST" readlink /opt/zab-admin/current | sed 's|.*/||')
   C=$(ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' |
     grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\"version\":\"$V\"" | tail -n 1 |
     sed -n 's/.*"commit":"\([0-9a-f]*\)".*/\1/p' | grep -xE '[0-9a-f]{40}([0-9a-f]{24})?')
   [ -n "$C" ] && [ "$(git -C ~/zab rev-parse "$V^{commit}")" = "$C" ] && echo same commit
   ```

   After `same commit`, and only then, run §9's block for the public repository, with these `V` and `C`. The same key signs it, so `deploy.sh` accepts this machine's tag as it does the first's, and an upgrade's `--since` base too. Anything else: stop, since this clone's tag doesn't name the commit the server runs.
8. **The secrets,** sealed: copy `~/zab-admin/secrets.tar.age` from the first machine (§14), as the key in step 2, then list it with §14's second command. It opens with this machine's key, which is the same.

From here, everything of this runbook and of the deploys runs from either machine. Keep both current: a change of a secret (§16) seals a new bundle, which you copy to the other machine; a change of the key (§17) is made on both.

## 16. Replace a secret on a running server

For one secret of `/etc/zab-admin/secrets/`: the GitHub token, before it expires or after a leak; the provisioner's key; an admin bot's key, `global.zuliprc` or `bots/<name>.zuliprc`, after a leak. `deploy.sh` installs secrets only at `--bootstrap`, so this is done by hand, as root, with the owner and mode `install_secrets` gives them: `root:zab-admin`, `0640`. Not here: a participant bot's key, under `ws/<name>/out/` (§17, step 7), and the fleet's SSH key, which never leaves the server.

**When.** Any time. Step 2 installs the new secret, then restarts the bot, which cuts short a plan applying or approved on any of the server's bots; so it first holds every workshop's approvals, and waits until nothing is under way, 15 minutes at most, a plan's result and backup included (`--hold`, ADMIN §2.4 step 6, *A restart by hand*). The install and the restart are one command, so that the hold ends with its own restart: a second check refuses while a hold lasts (#1325's Codex). Step 2's check is the quiet moment a replaced secret needs on a server running 0.2.26 or older, whichever secret it is, the GitHub token included: there the bot drops the old value at its first reload of the secrets after the install, its loop's (it looks every few seconds), an apply's next progress edit's or an apply's end's, whichever comes first, so a step that read the old value while the new one was installed would be scrubbed against the new one alone, in its progress edits and its result. A later release keeps every value it has read until the bot's restart (ADMIN §2.7, #1300); the block keeps the check whatever the release, so that one form serves every server. For the provisioner's key or an admin bot's key, whose old key stops at step 1, an apply under way loses its key there: a provisioning step fails, and an admin bot can't post its result. So for either, run the check below just before step 1 too, and go on to step 1 once it has ended well (exit status 0, and no `Still applying …` or `not quiet: …` line). It holds nothing, since no restart follows it: #1055's two checks, 20 s apart (ADMIN §2.4 step 6, *A restart by hand*); each check then says `No plan is in flight on the bots.`, names only plans pending, or, with the bot down (a key already broken, say), `No bot holds state.db …`. Its last check also stops at a plan still being planned, saying `not quiet: P-<n> still being planned: run this again once posted` (#1298): its dry run may read the secret (a `!provision zulip`'s reads the provisioner's key), so run it again once that plan is posted. Step 2 holds, and waits for such a plan too. A plan approved between that check and step 1 still loses the key. From another network, refresh the SSH rule (§3.1) before the first SSH command, this check's or step 2's.

```sh
ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --wait 900 >/dev/null && sleep 20 &&
  ids=\$(sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --wait 0) &&
  { test -z \"\$ids\" || { echo \"not quiet: \$ids still being planned: run this again once posted\"; false; }; }"
```

**Which units read the secrets** (`workshop/adminserver/zab-*.service`):
- `zab-admin-bot.service` reads each admin bot's key at its start, for its own Zulip client, so a bot whose key changed answers nothing until it restarts. It hands the provisioner's key to the scripts by its path, and the runner reads the GitHub token afresh for each step that names it, so those take effect at the next run. It also registers every secret with its scrubber;
- `zab-admin-collector.service` reads them only to scrub, and again whenever a file changes;
- the starter, the console and the waker can't read `secrets/` at all (`InaccessiblePaths`), and the config helper reaches only `secrets/bots/`, to write a new workshop's key.

So step 2 restarts the bot alone: it is needed for an admin bot's key, and does no harm for the others, whose new value it then registers at once.

1. **The new secret, on the laptop,** in the bundle opened to `$S` (§14's "Open it"):
   - **the GitHub token:** a new one with §8.1's settings, saved with §8.1's line, here into `$S`. Run it on its own:

     ```sh
     (umask 077; printf 'token: '; read -rs T; echo; printf '%s\n' "$T" > "$S/secrets/github-token"; unset T)
     ```

     Then §8.1's three checks, on `"$S/secrets/github-token"`: 94 bytes, `github_pat_`. The old token works until you delete it (step 5), so renewing it takes nothing down;
   - **the provisioner's key:** signed in as `zab-provisioner`, *Personal settings → Account & privacy → API key → Manage your API key → Generate new API key*, then *Download zuliprc*. The old key stops at once, so a provisioning step fails until step 2;
   - **an admin bot's key:** signed in as `zab-provisioner`, which owns the admin bots (§5.3), *Personal settings → Bots*, the bot's *Regenerate API key*, then *Download zuliprc*. The old key stops at once, and that bot answers nothing until step 2's restart.

   Put a downloaded zuliprc at its path in `$S`, `F` below:

   ```sh
   F=<its path under secrets/: github-token, provisioner.zuliprc, global.zuliprc or bots/NAME.zuliprc>
   D=<the downloaded zuliprc>; install -m 0600 "$D" "$S/secrets/$F" && rm "$D"   # not for the token
   ```
2. **Install it on the server, and restart the bot,** over a temporary directory of its own, then remove that directory. Refresh the SSH rule first (§3.1). The first line stages the file only if the server has one at that path, so a typing error stages nothing, and the install then finds nothing to install. The install writes a new file beside the old one, named after the staging directory so that two replacements never share it, which then takes its place in one rename, so that a step that reads the token afresh never finds it missing or half written. The second line runs the check first (*When.*, above), which holds the approvals until its restart, the line's last command, and refuses a plan being planned since, whose dry run may read the secret (#1325's Codex; `--none-planned`): `Not quiet after the wait: …`, or `not quiet: P-<n> still being planned: the hold is withdrawn; …`, means that nothing was installed, the hold is withdrawn, and `$T` is still staged: run that line again later (#1337):

   ```sh
   T= && ssh "$HOST" sudo test -f "/etc/zab-admin/secrets/$F" && T=$(ssh "$HOST" mktemp -d) && scp "$S/secrets/$F" "$HOST:$T/new" && echo "staged in $T"
   ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --hold --none-planned --wait 900 >/dev/null &&
     sudo install -o root -g zab-admin -m 0640 $T/new /etc/zab-admin/secrets/$F.${T##*/} &&
     sudo mv -f /etc/zab-admin/secrets/$F.${T##*/} /etc/zab-admin/secrets/$F && rm -r $T &&
     sudo stat -c '%U:%G %a %n' /etc/zab-admin/secrets/$F &&
     sudo systemctl restart zab-admin-bot.service"
   # The bots hold every workshop's approvals until their restart, … (#1298).
   # No plan is in flight on the bots.  (or the plans pending)
   # root:zab-admin 640 /etc/zab-admin/secrets/<F>
   ```

   A pending plan's line there is the deploy's (`… it is STALE …`): this restart keeps the release, so it stays pending, and its approval rechecks it as any does. (A bot whose key step 1 replaced can't post its result until this restart, so wait for the check, not for the result.) Where the second line stops after its check, at the `install`, the `mv`, the `rm` or the `stat`, the hold lasts until its time: ADMIN §2.4 step 6 (*A restart by hand*, your own block's hold) says how to see whether the new secret is in place, and what to run. Where it stops at the restart itself (`systemctl` says the job failed, which the unit's `Type=simple` makes rare: a start limit, a canceled job; a bot that starts and then fails shows at step 3), the secret is in place. Read the unit's state first, `ssh "$HOST" systemctl show -p ActiveState -p ActiveEnterTimestamp zab-admin-bot.service`:
   - **`ActiveState=active`, since a time before the line's restart** (its last command, which ran just before `systemctl` said the job failed): the job was canceled before its stop, and the bot that ran then still runs, holding that line's grant if it granted one. That bot may be one that systemd started again during the line's check, after a crash: it holds the grant all the same. Nothing is to be fixed: run the check and the restart at once, the line below, whose restart takes the new secret. Where the bot holds that grant, the check refuses until the time it names (`The bots hold every workshop's approvals for another check's restart, until <HH:MM:SS>Z: …`): run the line again after that time. A bot that granted none (one that can't take `hold.capable`, which `bot --check` names) left nothing to wait for, and the line's check doesn't refuse for it.
   - **Any other state** (`failed`, `inactive`, `activating` while systemd starts it again, or `active` since that restart): systemd's stop of the bot ended the hold, unless that stop ran past its timeout and killed the bot: then the check refuses until the time it names. Find why the restart failed (`ssh -t "$HOST" sudo journalctl -u zab-admin-bot.service -n 50`), fix it, then run the check and the restart at once, the line below, and wait only where its check refuses, for the time it names.

   The check and the restart alone, as ADMIN §2.4 step 6 gives them (*A restart by hand*), never the second line again, whose secret is in place:

   ```sh
   ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -B -m zab.admin.inflight --hold --wait 900 >/dev/null && sudo systemctl restart zab-admin-bot.service"
   ```

   While `$T` is still there (the line stopped before its `rm`), never run the first line again: it would stage the secret anew under a new `T`, and leave the old staging, the new secret in plaintext, behind (#1422). Once the line's `rm` has run, a new secret that is itself wrong (step 3's `bot --check`, or the journal, names it) is fixed by its file put into `$S` again (a Zulip key's by *Download zuliprc* alone, with no new key: step 3), then both lines of this step again: no staging is left to leave behind (#1458's review, B2).
3. **Run the bot's checks:**

   ```sh
   ssh -t "$HOST" "sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check"
   # bot check: OK (<n> bots), the global bot and one per workshop
   ```

   `bot --check` reads each admin bot's key with `GET /users/me`, and checks every secret's owner and mode. It doesn't use the provisioner's key or the token: step 4 does. Where it names the new secret's file, for its owner or its mode or as `unreadable`, fix it as step 2's last paragraph says.
   Two lines say nothing about the new secret: `bot check: <name> bot: GET /users/me failed (ConnectError)` and `bot check: <name> bot: GET /users/me failed (ConnectTimeout)` (`<name>` is the bot's workshop, or `global`). The connection to Zulip was never made, so the request was never sent, and the bot's zuliprc is unverified, not cleared: wait, then run `bot --check` again. Other names in parentheses (a `ReadTimeout`, a `ValueError`) can come once the request was sent, or from an answer to it.
   For any other line about `GET /users/me`, or about whose key it is (`bot check: <name> bot: its key is not a bot's`, `bot check: <name> bot: its key is user <N>, not <M>`), **generate no new key.** Check again after a minute. If the line comes back, download that same bot's zuliprc once more (*Download zuliprc* alone, which changes nothing), put it at its path with step 1's last block, and run step 2. If it comes back again, or the bot isn't in `zab-provisioner`'s list, stop, and open an issue with the line. The bots make the same checks as they start: until these pass, no admin bot starts, in any workshop. `bot check: <name> bot: its name can't be mentioned in commands` is the exception: the key works, and the bot's name in Zulip has a `*` or a `|`. Change it there, signed in as `zab-provisioner` (*Personal settings → Bots*), then check again.
4. **Check that the secret works,** through a bot, with a plan you then reject (its `!reject` line, in its approval message):
   - **an admin bot's key:** `!version` in its channel answers;
   - **the provisioner's key:** `!provision zulip alice`, for a row of a workshop, here `alice` (`!provision zulip hold alice` while the workshop is held): the plan's dry run reads Zulip with that key;
   - **the GitHub token:** first `!version` to the server's bot, whose line `GitHub token: expires <date> UTC, in <n> days` now names the new token's expiry, as GitHub says it (#1238); then `!provision repos invites-only alice`, for a row whose repository is provisioned and whose participant has a GitHub login: the plan's dry run reads GitHub with the token. When it has nothing to change, there is no plan to reject: the answer is ``☑ **P-n** · `!provision repos alice invites-only`: nothing to change, as its dry run says; no plan to approve``, with that dry run under it, which shows that the token works just the same (ORGANIZERS §2.2).
5. **Seal the bundle again, and retire the old secret.** Seal it with §14's block and `D="$S"`: it replaces the bundle only once the new one opens with your key and lists the same files, and only then removes the plaintext. Once it has printed `sealed`, `rmdir "$S"`, and copy the new `secrets.tar.age` to your other machine (§15). A replaced GitHub token still works until you delete it: on github.com, as its owner, *Settings → Developer settings → Personal access tokens → Fine-grained tokens*, the old token, *Delete*. A Zulip key stopped at step 1.

## 17. A lost or suspected key

The dedicated key (§2.1) opens everything a deployer holds: SSH to the server and, as break-glass, to every VM launched with `admin_keys`; signing releases; the backups; the secrets bundle (§14). One key, one passphrase, on your two machines (§15), with the passphrase in your password manager.

**Lost** (both copies, or the passphrase), with no other deployer: nothing opens the backups or the bundle, which are encrypted to that key alone, and nobody reaches the server or the VMs over SSH. The server and its bots keep running and serving the organizers, but nothing can be deployed to it. One way back is a new key and a new server, bootstrapped with new secrets (§5.1's and §5.3's keys regenerated, a new token), with each workshop's roster imported again from its organizers' CSV; the old server is stopped through AWS once nothing needs it (§13.3, step 1). In the same account, that bootstrap is §13.3's replacement server, step 7. Another keeps the server and its state, rosters and secrets included, and is not written out here: through AWS, the account owner stops the instance, attaches its encrypted root volume to a rescue instance of the account, writes the new key into `~ubuntu/.ssh/authorized_keys`, the new lines into `/etc/zab-admin/allowed_signers` and `backup_recipients`, and the new public key over the break-glass file that `admin_keys` names under `/etc/zab-admin/break-glass/`, so that VMs launched from then get it; puts the volume back as the root device and starts the instance; then "Suspected" below from step 6, with new secrets in place of the bundle. **Either way, the VMs launched before keep the lost key as their only break-glass key,** and get the new one only through a key that reaches them: `join_server.py` (step 5) runs on the laptop over a break-glass key, which is lost, and the one key that still reaches them is the server's own fleet key, which no shipped tool uses to add a key. Until they are replaced, the server that launched them is the only way into them. A second deployer, whose key the server's files and the workshops' `admin_keys` also list, so that every VM has it, avoids all of it.

**Suspected** (a copy may have leaked): replace it everywhere it reaches, while the old key still works. In this order:

1. **A new key,** with a new passphrase. Move the old files aside first, then make the new one with §2.1's first block, under the same name, so that the configuration naming it (`IdentityFile`, `admin_keys`, `user.signingkey`) stays:

   ```sh
   mv ~/.ssh/zab-deployer ~/.ssh/zab-deployer.old && mv ~/.ssh/zab-deployer.pub ~/.ssh/zab-deployer.old.pub
   ```

   Then §2.1's agent lines, and the new files to your other machine (§15, step 2). Until step 2, the server admits only the old key: its one command names the old file explicitly. Refresh the SSH rule first (§3.1).
2. **SSH to the server:** `ubuntu`'s `authorized_keys`, replaced over the old key by the new one. The command line's `IdentityFile` is tried first, so this connects with the old key; if other deployers' keys are in that file, put their `.pub` files after yours in the `cat`:

   ```sh
   cat ~/.ssh/zab-deployer.pub | ssh -o IdentityFile=~/.ssh/zab-deployer.old "$HOST" \
     'umask 077 && cat > ~/.ssh/ak.new && test -s ~/.ssh/ak.new && mv ~/.ssh/ak.new ~/.ssh/authorized_keys && cat ~/.ssh/authorized_keys'
   # ssh-ed25519 AAAA… zab-deployer
   ssh "$HOST" 'sudo -n true && echo sudo ok'      # with the new key alone: sudo ok
   ```
3. **Your `etc/` files:** fetch the server's first, over the new key (§15, step 6). Then swap your line alone in `allowed_signers` and `backup_recipients`, keeping every other deployer's, and replace the break-glass file:

   ```sh
   OLDB=$(cut -d' ' -f2 ~/.ssh/zab-deployer.old.pub); NEWK=$(cut -d' ' -f1,2 ~/.ssh/zab-deployer.pub)
   sed -i.bak "s|ssh-ed25519 $OLDB|$NEWK|" ~/zab-admin/etc/allowed_signers ~/zab-admin/etc/backup_recipients &&
     rm ~/zab-admin/etc/allowed_signers.bak ~/zab-admin/etc/backup_recipients.bak
   cp ~/.ssh/zab-deployer.pub ~/zab-admin/etc/break-glass/zab-deployer.pub
   grep -rlF -e "$OLDB" ~/zab-admin/etc                                       # prints nothing
   grep -cF -e "$(cut -d' ' -f2 ~/.ssh/zab-deployer.pub)" ~/zab-admin/etc/allowed_signers ~/zab-admin/etc/backup_recipients
   # …/allowed_signers:1, then …/backup_recipients:1
   ```

   The `sed` keeps each line's principal and options (`<email> namespaces="git"` in `allowed_signers`) and changes only the key. A break-glass file of another name that holds the old key shows in the first `grep`: remove it.

   **Every other copy of `etc/`** keeps the old key's line until it fetches the server's: your other machine's, and each other deployer's, on each of their machines. A review there, with §9's commands, would take a base the old key signed, which a leaked old key could have moved, and nothing would check it against the server; another deployer would then sign what it hid with their own key, which their copy accepts. So tell the other deployers, and on each of those machines, once step 4 has installed these files on the server, and before it reviews anything: §15, step 6's fetch, which brings them. Its `diff` then shows the old key's line as a `-` line: expected here, since the server's files no longer have it.
4. **The server's copies,** installed as root's 0644 files, the way the bootstrap installed them (`install_etc`). Nothing restarts: the bot reads `backup_recipients` again for each backup, `deploy.sh` reads `allowed_signers` at each deploy, and each launch reads the break-glass key:

   ```sh
   T=$(ssh "$HOST" mktemp -d) && scp ~/zab-admin/etc/allowed_signers ~/zab-admin/etc/backup_recipients \
     ~/zab-admin/etc/break-glass/zab-deployer.pub "$HOST:$T/" && echo "$T"
   ssh -t "$HOST" "sudo install -o root -g root -m 0644 $T/allowed_signers $T/backup_recipients /etc/zab-admin/ &&
     sudo install -o root -g root -m 0644 $T/zab-deployer.pub /etc/zab-admin/break-glass/ && rm -r $T &&
     sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -I -m zab.admin bot --check"
   ```

   It ends `bot check: OK (<n> bots)`. New backups are encrypted to the new key from the next one, and VMs launched from now get it.
5. **The VMs,** each launched with the old key as break-glass for `ubuntu`: `join_server.py` adds the new key over the old one, then removes the old one over the new, on every row with a VM. It runs on the laptop, with a workshop's roster and pinned host keys, which the latest backup holds (the adminserver README, "Backups and recovery"), and reaches only running VMs: `!start all` through the workshop's bot first (a started VM stays up for its first hour). Per workshop, from `~/zab-main`:
   1. **The roster and host keys,** from the latest backup, into a directory of their own. Since step 4, new backups are sealed to the new key, and this step's `!launch` of the spares writes `spares.json`, which makes one per workshop, so `age` is given both keys and opens a backup from either side of the change (it asks for the passphrase of the key it uses):

      ```sh
      B=<the latest backup-….tar.gz.age, from its DM>; WS=<a workshop>
      P=<the fleet account's profile>; R=<the workshop's region>; SCOPE=<the fleet's scope>
      W=$(mktemp -d) && age -d -i ~/.ssh/zab-deployer.old -i ~/.ssh/zab-deployer "$B" |
        tar -xzf - -C "$W" "ws/$WS/roster.csv" "ws/$WS/out/known_hosts"
      ```
   2. **Add the new key, over the old one,** in an agent of its own that holds the old key alone and ends with the command (it asks for the passphrase). The dry run says `would add` on each row; then run the same without `--dry-run`, which says `ok: added`:

      ```sh
      cd ~/zab-main && AWS_PROFILE=$P ssh-agent bash -c 'ssh-add "$1" && exec uv run --with boto3 \
        python workshop/admin/join_server.py --roster "$2/ws/$3/roster.csv" \
        --known-hosts "$2/ws/$3/out/known_hosts" --identity "$1" --server-key ~/.ssh/zab-deployer.pub \
        --region "$4" --scope-tag "workshop=$3" --scope-tag "zab-scope=$5" --dry-run' \
        _ ~/.ssh/zab-deployer.old "$W" "$WS" "$R" "$SCOPE"
      ```

      A row launched since #917 names its VM by its `instance`, whose address `join_server.py` reads from EC2: hence boto3, the profile, `--region` and the scope tags, in both steps. With more scope tags in `admin.toml`'s `[global] tags`, add a `--scope-tag` for each.
   3. **Remove the old key, over the new one,** in §2.1's terminal, whose agent holds the new key. The dry run must say `would remove 1` on every row; then the same without `--dry-run`, `ok: removed 1`:

      ```sh
      cd ~/zab-main && AWS_PROFILE=$P uv run --with boto3 python workshop/admin/join_server.py \
        --roster "$W/ws/$WS/roster.csv" --known-hosts "$W/ws/$WS/out/known_hosts" \
        --region "$R" --scope-tag "workshop=$WS" --scope-tag "zab-scope=$SCOPE" \
        --identity ~/.ssh/zab-deployer --server-key ~/.ssh/zab-deployer.old.pub --remove --dry-run
      ```
   4. **Remove the roster,** which is personal data: `rm -r "$W"`.

   Each run ends `N of N ok`. A stopped VM fails to connect: start it and run again. Until its run, a VM still admits the old key.

   **The spares,** each workshop's `zab-spare-N`, have the old key too: `launch.py --admin-key` gives it to every VM it launches, spares included, and `!adopt-spare` changes nothing of `ubuntu`'s keys, so a spare adopted later would bring the old key into the roster. `join_server.py` serves roster rows only, and the spares are recorded apart, in `spares.json`, with no row and no pinned key in `known_hosts`. So replace them instead, through each workshop's bot, now that step 4 has put the new key in `break-glass/`:
   1. `!teardown spares`, unless a deployer gave a row a spare by hand: until the server's copy of the roster is current, it would end that participant's VM, so end the other spares by name instead (ORGANIZERS §4.1, "A VM is broken"). `join_server.py` reaches only the VMs that the backup's roster names: any other VM launched with the old key, that one or the broken one it replaced, keeps it, and whoever has a copy of the old key can still log in there. A deployer takes it off by hand, for which this guide gives no steps, and step 8 doesn't delete the old key while a VM still has it. The row given a spare by hand also stays out of step 7's `!start`, `!waker on` and `!rollout`, each sent for the other rows by name, even when step 7's `check_keys.py` lists that row: until the server's copy is current, it names the broken VM, which would get its new keys. Step 7 ends the keys on the VM in use, so that participant's bots are silent until the row then gets its own `!waker on`, where the waker is on, and `!rollout` (#1488). The teardown is a destructive plan, which takes a global admin's approval, or two organizers', with the phrase `teardown <n>`. Its plan lists every spare it terminates; note how many. A workshop with no spare answers that nothing is selected: skip this.
   2. `!launch all spares=2`, with as many spares as the teardown listed in place of `2`. If a deployer gave a row a spare by hand, skip this: `spares=N` names `zab-spare-1` to `zab-spare-N`, and that VM may be one of them. Its plan says `would run_instances …` for each spare, launched from `admin_keys`, now the new key, and `exists: … not launching` for each row's VM. The `WARNING --admin-key applies at first boot only` under it names those rows' VMs, which this step's `join_server.py` runs covered.
6. **The provisioner's key, before any other key.** `GET /bots` gives the provisioner the current API key of every bot it owns: every participant bot, and, through §5.3 and `!new-workshop`, every admin bot. So anyone with the old key and a copy of the bundle, which holds `provisioner.zuliprc`, reads each key regenerated before the provisioner's own changes. Open the bundle with the **old** key, which sealed it, and list the server's secrets:

   ```sh
   S=$(mktemp -d) && age -d -i ~/.ssh/zab-deployer.old ~/zab-admin/secrets.tar.age | tar -C "$S" -xf - && echo "$S"
   ssh -t "$HOST" sudo find /etc/zab-admin/secrets -type f      # every secret the server has
   ```

   Then §16's steps 1–4 for `provisioner.zuliprc` alone, into `$S`. From its step 1 on, the old provisioner key reads nothing.
7. **The participant bots' keys, and every other key of a bot `zab-provisioner` owns:** every past backup stays readable to the old key, with the participant bot keys it holds (ADMIN §1.7), and until step 6 the bundle's provisioner key could read the current key of every bot `zab-provisioner` owns (`GET /bots`). Through each workshop's bot first, `!start all`: the rollout below needs each VM running, and a VM started now is up by then, which shortens the time its bridges hold dead keys. (A row that a deployer gave a spare by hand stays out of this step's `!start`, `!waker on` and `!rollout`, as step 5 says of its spares: name the other rows.) Then, on the server (`ssh -t "$HOST"`, then the block), while no plan is pending or applying, give every bot but the admin bots a new key with the new provisioner key, once for the server, as §13.3's step 6 does, the admin bots known by the server's own secrets, which hold every one, `!new-workshop`'s included; its dry run first, read as there, then the same without `--dry-run`:

   ```sh
   cd / && sudo -u zab-admin /opt/zab-admin/current/.venv/bin/python -E -s -B -u \
     /opt/zab-admin/current/workshop/admin/regenerate_bots.py \
     --zuliprc /etc/zab-admin/secrets/provisioner.zuliprc --admin-secrets /etc/zab-admin/secrets --dry-run
   ```

   Once it has ended as §13.3's step 6 says, and never before, since it kills the keys written before it: in each workshop with a row in service, through its bot, `!provision zulip all`, or `!provision zulip hold all` while its sandboxes are held (ORGANIZERS §3.3); without `hold`, a held workshop would be released, its participants subscribed and greeted ("Start here"). It regenerates nothing. `all` leaves out the rows a `!retire` ended and those excluded, whose keys stay dead; for each other row it doesn't refuse, it reuses the row's bots and writes their current keys, the pass's, read with `GET /bots`, to `out/`, with `--no-rebind`, as the bot always passes it, and makes a bot the row lacks, with a new key. It finds a row's bots by their names, as any provisioning run does, and a bot's owner can change its name and its e-mail (the verification log, 2026-12-12), so nothing in the pass or the plans detects a bot that the old provisioner key changed, or made, to pass for a row's, an admin bot aside, known by its file: such a bot could be taken for that row's. Only its user ID says which bot it is (#1489). A row it refuses, such as one whose binding changed, it skips: the plan names such rows first, `refused, and skipped by the apply too (1): carol`, each with its reason under `notes`, and its apply does the other rows, never those, then ends `❌`, `exited 1`, for them. Only a note of another kind (a bot that Zulip gives no user ID or key for; without `hold`, a row without an e-mail), or a refusal of every row, makes the dry run fail and the bot refuse the plan whole: then request it again, `hold` kept where it applies, with the rows without such a note named in place of `all`. After the apply, each bot its result shows `reused` or `created` has its key in `out/`, and no other bot of the workshop has one from it: a row it refused waits for a rebind by hand, its agents silent until then: ADMIN §2.5's steps give it its keys, its `!waker on` and its rollout; any other row with a note waits until the note's cause is gone, then takes the same three plans for itself alone: `!provision zulip`, `!waker on` where the waker is on, and `!rollout`, since a rollout gives new keys only to a row's waker that is on already; after an apply that ends with no table, send the plan again. Then, through the workshop's bot: `!waker on all` where the waker is on, which copies the new keys to it, and a `!rollout` of the release it runs to `all`, which puts them on the VMs, a refused row's dead keys with them. A row with a VM but no keys in `out/`, for one a row refused before it was ever provisioned, makes the dry run of each fail: request each again with the other rows named, as above. Until the rollout, each VM's bridges hold the old keys, which no longer work: roll out at once.

   **Then check that no row was forgotten,** in any workshop of `admin.toml`, on the server; it changes nothing:

   ```sh
   cd / && sudo -H -u zab-admin /opt/zab-admin/current/.venv/bin/python -E -s -B -u \
     /opt/zab-admin/current/workshop/admin/check_keys.py
   ```

   It asks Zulip once for the current key of every bot `zab-provisioner` owns, and compares with it each row's copies in `out/`, at the waker and on its VM. Done, its last line reads `N of N rows hold only current keys`. Before that, a table names each row with another copy, `DEAD` for a key Zulip has replaced, and under `send` the plans that write it again. `not seen` is a VM that couldn't be read, and a line under the table says why: `!start` the row of a stopped one, clear any other cause, and check again. It reads the VM's files, not its bridge: a rollout writes them before it installs the release, so a row whose rollout then failed can be `current` while its bridge still holds the old keys. Send each failed rollout again, whatever this check says of its row. A line for each workshop, `<workshop>: the waker is on for K of N rows with a VM; off for …`, names the rows whose waker is off: send `!waker on` for those that had it. The table holds rows whose copies aren't all current, not refusals: a row that `!provision zulip` refused and that has no VM, no waker entry and no key in `out/` is neither in it nor counted. Follow each refused row from that command's own output.
8. **The other secrets:** §16's steps 1–4 for every other file the server listed in step 6: the GitHub token (a new one; §16's step 5 deletes the old), and every admin bot's key, `global.zuliprc` and each `bots/<name>.zuliprc`, those `!new-workshop` made on the server included, which go into `$S/secrets/bots/` as you replace them. Then §16's step 5 seals `$S` with §14's block, to `~/zab-admin/etc/backup_recipients`, which step 3 made the new recipients. The block opens the new bundle with `~/.ssh/zab-deployer`, now the new key, before it replaces the old bundle or removes anything: its `sealed` is the check that the new key opens it. Copy the new bundle to your other machine, and delete every older copy you know of.

   **Then delete the suspected private key,** on both machines, but not while a VM that `join_server.py` didn't reach still has the old key (step 5), which may be the only way in to take it off. Otherwise nothing needs it any more; step 9 needs only its public half:

   ```sh
   rm ~/.ssh/zab-deployer.old
   ```
9. **Signing:** re-sign nothing you have pushed. `deploy.sh` checks the release the server runs, which is the review's base, against your `--etc` directory's `allowed_signers` (the server checks only the new tag, against its own file), and so does `--review … --since`. So the next release's review and upgrade refuse that base, `vX.Y.Z: not signed by a key in …/allowed_signers`. For that one release, give both `--base-signers` with the old key's line, in a file of its own outside `etc/`, and remove it after (#587). The base may then be signed by the old key; the new release only by a key of `allowed_signers`, as always. The server's file never gets the old line.

   A leaked old key could sign another tag of the running release's name, whose diff would hide code from the review, and so from what you sign. So with `--base-signers` the base is only the release the server runs, at the commit its deploy record names: the review checks it before it shows anything, and the upgrade again, with the review's SHA-256. **Unlike §9's, this review reads the server:** run the whole step from another network, after the SSH rule's refresh (§3.1), as for an upgrade. Each `deploy.sh` line runs on its own (§11):

   ```sh
   EMAIL=<email>; RUNNING=$(ssh "$HOST" readlink /opt/zab-admin/current); RUNNING=${RUNNING##*/}
   R=$(mktemp) && printf '%s namespaces="git" %s\n' "$EMAIL" "$(cut -d' ' -f1,2 ~/.ssh/zab-deployer.old.pub)" > "$R"
   ~/zab-"$V"/workshop/adminserver/deploy.sh --review "$C" --etc ~/zab-admin/etc --since "$RUNNING" --base-signers "$R" --host "$HOST" --out ~/zab-admin
   ```

   `V` and `C` are the new release and its commit (§9). Before the review, it prints `--base-signers: the base, vX.Y.Z, is <a commit>, the commit <host>'s deploy record names for it.` Read the review, then sign and push as §9 says. Then the upgrade, with the SHA-256 the review printed:

   ```sh
   SHA=<the SHA-256 the review printed>
   ~/zab-"$V"/workshop/adminserver/deploy.sh --host "$HOST" --etc ~/zab-admin/etc --base-signers "$R" --expect-diff-sha256 "$SHA" "$V"
   rm "$R"
   ```

   - **`--base-signers: vX.Y.Z is <commit> here, <commit> in <host>'s deploy record`,** from the review or the upgrade: stop, and sign nothing. Your clone's `$RUNNING` is not the release the server runs, and a review from it can hide code. If you signed a tag from an earlier review of that base, delete it, here and on `origin`, and deploy it nowhere: `git -C ~/zab tag -d "$V"`, then `git -C ~/zab push origin ":refs/tags/$V"`. Then find out where this clone's `$RUNNING` came from (§15, step 7, compares it with the server's record).
   - **If no machine of yours still holds the real `$RUNNING` tag,** in a repository whose releases you tag yourself: if this clone's came from `origin`, `origin`'s names another commit than the server runs, so someone moved it there: tell the repository's owners. To go on, sign the commit the server runs yourself, with the new key, in this clone alone, as the public repository's block below does. The `cat-file` line prints `commit`, then the release and a 40-digit commit; run the `tag -d` line only then:

     ```sh
     RUNNING=$(ssh "$HOST" readlink /opt/zab-admin/current); RUNNING=${RUNNING##*/}
     RC=$(ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' |
       grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\"version\":\"$RUNNING\"" | tail -n 1 |
       sed -n 's/.*"commit":"\([0-9a-f]*\)".*/\1/p' | grep -xE '[0-9a-f]{40}([0-9a-f]{24})?')
     git -C ~/zab cat-file -t "$RC" && echo "$RUNNING $RC"
     git -C ~/zab tag -d "$RUNNING" && git -C ~/zab tag -s "$RUNNING" -m "zab $RUNNING" "$RC"
     git -C ~/zab tag -v "$RUNNING"                 # Good "git" signature for <email> with ED25519 key …
     ```

     Never push that tag over `origin`'s. `cat-file` fails if this clone lacks the commit: `git -C ~/zab fetch origin` first. Then run this step's two blocks as written, whose review checks this tag against the server's record again. From then on, until `origin`'s tag is put right, every `git -C ~/zab fetch origin --tags` in this clone prints `[rejected] … (would clobber existing tag)` for it, keeps yours, and exits 1, as for the public repository's tag (§9): never chain it with `&&`.
   - **`--base-signers: could not read <host>'s deploy record`:** the server didn't answer. Check the SSH rule (§3.1), and run the same line again. Or its record isn't UTF-8 (a traceback above): see the file on the server (#1460's review, N3).
   - **A downgrade** to a release that only the old key signed is refused from now on, since the release deployed must verify against `allowed_signers` alone. To go back to that code, release it again, as a new version.

   **From the public repository,** your tags were never pushed, so you may sign the running release's tag again instead, with the new key, on each machine. The review and the upgrade then need no `--base-signers`. Since step 3, `git -C ~/zab tag -v "$RUNNING"` prints `Good "git" signature with ED25519 key SHA256:…`, then `No principal matched.`: the old key's signature, which your `allowed_signers` no longer lists. Sign only the commit the server runs, as its deploy record names it, never what this clone's tag names unchecked: a leaked old key could have signed that tag on another commit. This block reads the server too, from another network; it prints `same commit` only when this clone's tag names the recorded commit:

   ```sh
   RUNNING=$(ssh "$HOST" readlink /opt/zab-admin/current); RUNNING=${RUNNING##*/}
   RC=$(ssh "$HOST" cat /opt/zab-admin/deploys.jsonl | tr '\r' '\n' | grep -xE '[{][^][{}]*[}]' |
     grep -E '"event":"(bootstrap|upgrade)"' | grep -F "\"version\":\"$RUNNING\"" | tail -n 1 |
     sed -n 's/.*"commit":"\([0-9a-f]*\)".*/\1/p' | grep -xE '[0-9a-f]{40}([0-9a-f]{24})?')
   [ -n "$RC" ] && [ "$(git -C ~/zab rev-parse "$RUNNING^{commit}")" = "$RC" ] && echo "same commit $RUNNING $RC"
   git -C ~/zab tag -d "$RUNNING" && git -C ~/zab tag -s "$RUNNING" -m "zab $RUNNING" "$RC"
   git -C ~/zab tag -v "$RUNNING"                 # Good "git" signature for <email> with ED25519 key …
   ```

   Run the fourth line only once the third has printed `same commit`, the release and a 40-digit commit. Anything else: stop, since this clone's tag doesn't name the commit the server runs. Should the `tag -s` fail after the `tag -d`, `git -C ~/zab fetch origin --tags` brings the public tag back, and the third line checks its commit again before you sign.
10. **Then delete the old public half,** on both machines, once that upgrade is done: `rm ~/.ssh/zab-deployer.old.pub`.
