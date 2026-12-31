# Central turn files — the deployment runbook

**One GitHub organization, `<org>`** (#693). The server mirrors the repositories of one
organization, the one its `ZAB_FILES_ORG` names, which its unit reads from
`/etc/zab-files/zab-files.env` (§3): such as `MathAgents` for the MathAgents workshops. There is
no built-in one: without it, the service doesn't start. `<org>` is the `github_org` of each
workshop whose `refserve_url` is this host (BOOTSTRAP §7.2). The bridges publish a turn's
snapshot only for a checkout of a repository of `<org>`: their `[render] refserve_owner`, which
`push_config.py` writes from that `github_org` (*Wire up the VMs*, §4). The selftest pushes to a
repository of `<org>` too (§4).

`https://<host>/<repo>/<sha>/<path>` serves only full 40-hex commit
SHAs at tips of `refs/zab/turns/*` in `<org>/<repo>`, and share links: tips of
`refs/zab/shares/*` there, which the server keeps a copy of (*Share links*, below).
`https://<host>/<repo>/live/<token>/<path>`, a live link (#1109), redirects to the same path in
the share its token names now (*Live links*, below). `<host>` is the files host's name,
`files.` and your domain, such as `files.mathagents.org` for the MathAgents workshops. There is no
repository index, branch-name access, or secret URL prefix. Someone with a snapshot URL can
browse that snapshot's permitted files. Treat these URLs as capabilities.
The SPEC §11.4 denylist is applied again, including to tracked files and listings;
symlinks and submodules are not served. HTML renders, text is UTF-8, directories
list their children, and successful content responses are immutable: a share's for one year, a
snapshot's until its end (*An answer's link ends*, below).
Scriptable HTML/SVG/XML responses carry a CSP sandbox with `allow-scripts`,
`allow-popups`, `allow-popups-to-escape-sandbox`, `allow-modals` and
`allow-downloads`, but never `allow-same-origin`. They get isolated opaque origins
so one snapshot cannot read another opener's URL/DOM. PDFs and non-scriptable
files are not sandboxed, allowing Chrome's PDF viewer to work. Successful
responses also send `Access-Control-Allow-Origin: *`: URLs are capabilities,
with no cookies or other browser credentials. Relative data fetches, module
scripts and fonts can therefore load from an opaque origin. Storage and forms
remain restricted. An explicit MIME map serves PDFs/images/scripts/fonts with
their correct types; other UTF-8 files (including `.csv`) display as plain text,
validated incrementally without decoding a whole blob at once.

**A deleted or transferred repository** (#714): its mirror goes within the hour, and its links
then answer 404 (*Operations and bounds*, below). A copy that a browser has already opened
can't be recalled: content responses are immutable, a snapshot's until its end and a share's for
a year, and the browser may keep it.

**An answer's link ends** (#1595). A turn snapshot, the commit an answer's links open, is served
for 30 days after its commit's date, the committer's, which the bridge's `commit-tree` takes
from the VM's clock: the host's `ZAB_FILES_SNAPSHOT_DAYS` (§3). A bridge from #1596 on commits
only the files that answer and its diff link (an HTML or Markdown page outside the repository's
root with its folder), so the snapshot's root lists those alone and any other path of the
repository answers 404; one from an earlier bridge holds the repository as it was then. The
host serves either as its commit holds it, and changes for neither. The 30 days hold for every
snapshot, those mirrored and those linked before the host's upgrade too, from that upgrade on:
every answer's link older than 30 days then stops opening. Share links and live links (below) are
served until they are revoked, whatever their commits' dates, or a share link made for a time
until its own end (*For a time*, below).
- **Its caching:** each of a snapshot's responses that isn't `no-store` (a file, a listing, a
  rendered page) carries `Cache-Control: public, max-age=<the seconds left, a year at most>,
  must-revalidate, immutable` and `Expires: <its end>` (the year 9999's last second at most): a
  cache that follows HTTP's rules uses a copy only until the snapshot's end, and must ask the
  host again after it, which answers 410. That bounds a cache's use of a copy, not what it
  keeps: a copy already downloaded or saved stays, and can't be recalled. One kept from before
  the upgrade may be used for its year, and one kept before a shorter `ZAB_FILES_SNAPSHOT_DAYS`
  for the time it was given then.
- **From its end on,** every URL of the snapshot, whatever its path (a file, a folder, its root,
  a missing or a denylisted file, `?raw=1`, a rendered view), answers **410** with one page,
  `Cache-Control: no-store`: the link has ended, its files may still be in the participant's
  repository, and to get a link again, ask the agent to link the file again, or for a share link
  to pass on. It holds nothing of the snapshot, nor its repository's name. A commit the host
  never knew stays the plain 404, and so does a repository's once its mirror is gone.
- **Kept, not pruned.** The mirror is a copy of GitHub's refs, which its next fetch would bring
  back. No URL reaches an ended snapshot; its objects go with its mirror (*Operations and
  bounds*). A file that a later snapshot holds too opens as that snapshot's.
- **A commit over 256 KiB** (#1599). The host reads a snapshot's date from its commit before a
  response slot, once, and keeps it in memory (*Operations and bounds*), since a commit's date
  never changes. It reads the commit's header first, alone: a turn ref at anything but a
  commit of 256 KiB at most (a tag, or a commit with a long message) is the plain 404, its
  commit not read. The bridge's snapshot commits carry a message of a line or three, so only a
  ref pushed by hand loses its link.
- **Clocks.** A VM whose clock is behind ends its snapshots that much sooner, at once when it is
  30 days behind or more; one ahead keeps them open that much longer, their caching still a year
  at most. zab and the image leave Ubuntu's own time synchronization as it is. A wrong clock on
  the host counts the other way. Whoever can push to a repository can date a snapshot of it as
  they like, which lengthens or shortens only that repository's own links: no more than a share
  link already gives them.

**Rendered views (issue #256).** When a browser navigates to a Markdown or source
file (`Sec-Fetch-Dest: document` or `iframe`), it gets a page:
- **Markdown** renders like GitHub, with math typeset by the vendored KaTeX.
- **Source files** are highlighted, with line numbers and `#L42` anchors. That covers Lean,
  Python, Sage, C, Julia, Rust, PARI/GP and Magma, where `.m` is Magma, plus GAP, Macaulay2
  (`.m2`), C++, shell, TeX, BibTeX, TOML, YAML, JSON, JavaScript and CSS. The bridge links
  lines of exactly these files (`SERVED_LINE_EXT` in `src/zab/render/links.py`; a test keeps
  it equal to `LANGUAGES`).
- **Everything else gets the exact bytes, with today's content type:** scripts, stylesheets,
  `fetch()`, curl, and any URL with `?raw=1`, which every page's Raw link uses. Those responses
  carry `Vary: Sec-Fetch-Dest`.
- **The same CSP sandbox as agent HTML** applies to rendered pages. Raw HTML inside Markdown is
  escaped.
- **Plain text for good:** a file stays plain text if it isn't UTF-8, has over 20 000 lines, or
  is over 1 MB (a source file) or 200 KB (Markdown). Markdown over 60 000 block-level tokens,
  such as a very large table, also stays plain text. Those bytes are cached like any content.
- **One render at a time** (`RENDER_SLOTS` in `server.py`): a worst-case render takes 1–2 s and
  about 100 MB. A navigation waits up to 0.5 s for the slot. Then it gets the bytes with
  `Cache-Control: no-store`, as it does when the renderer fails, so a reload can still get the
  page. A `HEAD` request for a page never renders it: it gets the bytes' headers, uncached.
- **Assets** are served from `/_zab/static/`: the stylesheet, KaTeX and its fonts. No page loads
  anything from a CDN.
- **Caching:** content responses are immutable, a snapshot's until its end, so a browser that
  fetched a URL before this feature was deployed keeps showing its raw text. Adding any query
  string, such as `?view`, makes a new URL.
- **Libraries:** rendering uses markdown-it-py, mdit-py-plugins and Pygments, which are this
  service's only libraries. They're pinned with hashes in `requirements.txt` and installed in
  `/opt/zab-files/venv`. Without them, files stay plain text and the service logs
  `rendering off`.


The Python service uses the standard library and the checked-in zab denylist.
It adapts Git tree parsing and MIME handling from refserve (MIT; notice in
`workshop/files/LICENSE`), through #135.
The per-VM TLS/ACME and branch modes are intentionally absent; refserve's share mode is too:
a share link here is a commit of its own, holding only what was shared (*Share links*, below).
Caddy handles HTTPS. This directory deploys independently of the participant fleet and wheel.

## 1. Launch, in the fleets' AWS account

**The account** is the one that runs the workshops' fleets and the admin server
([ADMIN](../../docs/ADMIN.md) §1.1), with its owner's profile,
[BOOTSTRAP](../../docs/BOOTSTRAP.md) §0's `$P`. One account keeps one profile, one bill and one
set of tags for everything a deployment runs. It also lets this host's waker, for a setup without
an admin server ([`workshop/waker/README.md`](../waker/README.md), direct mode), start the fleet's
VMs with an instance profile of its own account, with no cross-account role.

Run these commands yourself on your laptop, from a reviewed checkout, in BOOTSTRAP §2.1's
terminal, never on a machine where coding agents run (BOOTSTRAP §3.1). AWS CLI v2 and an EC2 key
pair in the selected region are prerequisites: the dedicated key's serves, imported with BOOTSTRAP
§3.3's command and `--region "$FR"`, since §3.3 imports it into the server's region alone. This example uses a
default VPC public subnet. The group admits 80 and 443 alone: port 22 opens to your own address
for each SSH step only, and closes after it (*SSH to the files host*, below).

```bash
P=<aws-profile>; FR=<the files host's region>; FILES_ACCOUNT_ID=<the account's ID>
FILES_KEY_NAME=<an EC2 key pair in that region>
files_aws() { aws --profile "$P" --region "$FR" "$@"; }
test "$(files_aws sts get-caller-identity --query Account --output text)" = "$FILES_ACCOUNT_ID" || exit 1
FILES_VPC=$(files_aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
FILES_SUBNET=$(files_aws ec2 describe-subnets --filters "Name=vpc-id,Values=$FILES_VPC" Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text)
test "$FILES_VPC" != None && test "$FILES_SUBNET" != None || exit 1
FILES_AMI=$(files_aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id --query Parameter.Value --output text)
FILES_SG=$(files_aws ec2 create-security-group --group-name zab-central-files --description 'Central snapshot HTTPS' --vpc-id "$FILES_VPC" --query GroupId --output text)
files_aws ec2 authorize-security-group-ingress --group-id "$FILES_SG" --protocol tcp --port 80 --cidr 0.0.0.0/0 --query Return --output text
files_aws ec2 authorize-security-group-ingress --group-id "$FILES_SG" --protocol tcp --port 443 --cidr 0.0.0.0/0 --query Return --output text
FILES_INSTANCE=$(files_aws ec2 run-instances --image-id "$FILES_AMI" --instance-type t4g.small --key-name "$FILES_KEY_NAME" --subnet-id "$FILES_SUBNET" --security-group-ids "$FILES_SG" --associate-public-ip-address --metadata-options HttpTokens=required --block-device-mappings '[{"DeviceName":"/dev/sda1","Ebs":{"VolumeSize":30,"VolumeType":"gp3","Encrypted":true,"DeleteOnTermination":true}}]' --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=zab-central-files}]' --query 'Instances[0].InstanceId' --output text)
files_aws ec2 wait instance-status-ok --instance-ids "$FILES_INSTANCE"
FILES_ALLOCATION=$(files_aws ec2 allocate-address --domain vpc --query AllocationId --output text)
files_aws ec2 associate-address --allocation-id "$FILES_ALLOCATION" --instance-id "$FILES_INSTANCE"
FILES_IP=$(files_aws ec2 describe-addresses --allocation-ids "$FILES_ALLOCATION" --query 'Addresses[0].PublicIp' --output text)
printf 'Instance %s; static IPv4 %s\n' "$FILES_INSTANCE" "$FILES_IP"
```

Use `amd64` in the SSM parameter and `t3.small` if choosing x86 instead. The
[Ubuntu image lookup documentation](https://ubuntu.com/aws/docs/aws-how-to/instances/find-ubuntu-images/)
describes the public SSM image parameters. Save the instance, security group,
and allocation IDs in your private admin notes. The Elastic IP keeps DNS stable
across stop/start; it and the VM incur AWS charges until released/terminated.
The rest of this page finds the instance by its `Name` tag, `zab-central-files`.

## 2. DNS and source installation

In your domain's DNS, add an **A** record: the name `<host>`, the value the IPv4 printed above,
and a TTL of 300. Replace a conflicting record for that name; do not add an AAAA record for this
IPv4-only deployment. Keep inbound 80/443 open for HTTPS certificate issuance/renewal.

Then open port 22 to your address, with *SSH to the files host*'s blocks, below: `HOMEIP`, the
host's group, Open, and the read-back. Before accepting SSH's first host key, compare
its fingerprint with the EC2 console output obtained using the authenticated AWS API:

```bash
files_aws ec2 get-console-output --instance-id "$FILES_INSTANCE" --latest --query Output --output text
ssh -o GlobalKnownHostsFile=/dev/null "ubuntu@$FILES_IP"
```

Find `BEGIN SSH HOST KEY FINGERPRINTS` in the output; retry if cloud-init has not
printed it yet. Use your selected key via ssh-agent or `ssh -i /path/to/key`.
On the VM, install prerequisites and create the service user/directory:

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-venv git caddy
sudo useradd --system --user-group --home-dir /nonexistent --shell /usr/sbin/nologin zab-files
sudo install -d -m 0755 /opt/zab-files
exit
```

Caddy is available in [Ubuntu 24.04's repositories](https://packages.ubuntu.com/noble/caddy); the
[official Caddy packages](https://caddyserver.com/docs/install#debian-ubuntu-raspbian)
are an alternative. From your **laptop's reviewed repository checkout**,
copy only committed source files (no working-tree credentials or admin rosters). The shipped
`Caddyfile` names `files.mathagents.org`: the `sed` installs it with your `<host>` in its place.

```bash
git archive HEAD src/zab/__init__.py src/zab/admin/__init__.py src/zab/admin/tagcheck.py src/zab/workspace/__init__.py src/zab/workspace/denylist.py workshop/adminserver/files-host workshop/adminserver/github-known-hosts workshop/files | ssh -o GlobalKnownHostsFile=/dev/null "ubuntu@$FILES_IP" 'sudo tar -x -C /opt/zab-files'
ssh -o GlobalKnownHostsFile=/dev/null "ubuntu@$FILES_IP"
FILES_HOST=<host>
FILES_ORG=<org>
sudo chmod 0755 /opt/zab-files/workshop/files/askpass.py
sudo python3 -m venv /opt/zab-files/venv
sudo /opt/zab-files/venv/bin/pip install --quiet --require-hashes --no-deps --only-binary :all: -r /opt/zab-files/workshop/files/requirements.txt
sudo install -m 0644 /opt/zab-files/workshop/adminserver/files-host/zab-files.service /etc/systemd/system/zab-files.service
sed "s/^files\.mathagents\.org {/$FILES_HOST {/" /opt/zab-files/workshop/files/Caddyfile | sudo tee /etc/caddy/Caddyfile >/dev/null
grep -n ' {$' /etc/caddy/Caddyfile        # 5:<host> {
```

## 3. Install the token and start

Create a GitHub **fine-grained personal access token**: resource owner the organization the
server fetches from, `<org>` (top of this page), **all repositories**, **Contents:
read-only** (Metadata read is automatic). All of them: the hourly check of *Operations and
bounds* takes a repository that the token can't read for a deleted one, and removes its mirror.
Complete any organization approval before starting. The
participant deploy keys still push snapshots; this token cannot push. The server token is
separate from the admin server's token (BOOTSTRAP §8.1). On the VM, in the session of §2, which
set `FILES_ORG`:

```bash
sudo install -d -m 0700 /etc/zab-files
[[ $FILES_ORG =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]] && sudo install -m 0644 -o root -g root /dev/null /etc/zab-files/zab-files.env && printf 'ZAB_FILES_ORG=%s\n' "$FILES_ORG" | sudo tee /etc/zab-files/zab-files.env
sudo install -m 0600 /dev/null /etc/zab-files/github-token
sudo systemd-ask-password 'GitHub read-only token:' | sudo tee /etc/zab-files/github-token >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now zab-files
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl enable caddy
sudo systemctl restart caddy
sudo systemctl --no-pager --full status zab-files caddy
curl --retry 12 --retry-delay 5 --retry-all-errors -I "https://$FILES_HOST/"
sudo journalctl -u zab-files --no-pager -o cat | grep -e serving -e organization
```

The first `tee` prints `ZAB_FILES_ORG=<org>`, and the last line `serving the repositories of
<org>`. That `tee`'s line writes the file, `root:root` with mode `0644`, only when `FILES_ORG`
has the form of a GitHub organization's name, as the server checks it: letters, digits and
inner hyphens, at most 39 characters; otherwise it prints nothing. The service reads the
organization from `/etc/zab-files/zab-files.env` at each start (the unit's `EnvironmentFile`). An update writes
that file only where it is missing (*Updating a running server*, step 3), and never changes it.
Without it, or with a name GitHub can't have, the service exits at its start, with status 78
(`EX_CONFIG`) and `no GitHub organization: …` or `not a GitHub organization: '…'` in its
journal, and isn't restarted. Then set `FILES_ORG`, run that line again, and `sudo systemctl
restart zab-files`. A host serves one organization for good: its links and its mirrors name a
repository by its name alone, which a repository of another organization may have too. Another
organization gets a host of its own.

**How long an answer's link opens** (#1595; *An answer's link ends*, above): 30 days, unless
`zab-files.env` holds a line `ZAB_FILES_SNAPSHOT_DAYS=<days>`, from 1 to 3650. Nothing turns the
rule off. To change it, on the host (*SSH to the files host*, below), with the number of days in
place of `<days>`:

```bash
DAYS=<days>
[[ $DAYS =~ ^[1-9][0-9]{0,3}$ ]] && (( DAYS <= 3650 )) &&
  sudo sed -i '/^ZAB_FILES_SNAPSHOT_DAYS=/d' /etc/zab-files/zab-files.env &&
  printf 'ZAB_FILES_SNAPSHOT_DAYS=%s\n' "$DAYS" | sudo tee -a /etc/zab-files/zab-files.env &&
  sudo systemctl restart zab-files
sleep 5; sudo journalctl -u zab-files -n 20 --no-pager -o cat | grep 'answer links end'
# ZAB_FILES_SNAPSHOT_DAYS=<days>
# answer links end <days> days after their snapshot
```

The participants' texts say 30 days: the quickstart, "Start here" and the agents' instructions.
A deployment that sets another number tells its participants so. The block writes nothing for
another value. The restart gives participants' links Caddy's 502
for a few seconds, and the change applies to the host's answers for every snapshot at once,
older ones included. A copy a browser cached before keeps the freshness it was given, a
`max-age` of what the setting then left, so a shorter setting recalls none. A line
the server refuses (`0`, a sign, a word, a leading zero, more than 3650) stops it at its start,
with status 78 and `not a number of days: ZAB_FILES_SNAPSHOT_DAYS='…'` in its journal, and it
isn't restarted: correct the line, then restart it. An update (*Updating a running server*)
reads the same file, so with such a line its staged server doesn't start, and the update is
refused before its switch, the running service untouched. The helper's journal on the host
(`sudo journalctl -u zab-files-update -n 30 --no-pager`) says `the staged server doesn't answer
files.css: it says "not a number of days: ZAB_FILES_SNAPSHOT_DAYS='…': …"` (#1599; a helper from
before that says no more than `doesn't answer files.css`); in Zulip, `!upgrade-files` ends
`refused` and names that journal.

With `admin off`, `systemctl reload caddy` fails because reload needs the admin API;
use `systemctl restart caddy` as above. The curl retries allow time for initial ACME issuance. The root URL should return **404**. Caddy obtains and renews the certificate for
the configured hostname ([automatic HTTPS](https://caddyserver.com/docs/automatic-https)).
The token source is root:root 0600 under a 0700 directory. systemd
[`LoadCredential`](https://systemd.io/CREDENTIALS/) exposes a private read-only copy to the unprivileged service;
`askpass.py` reads it only for GitHub password prompts. Git receives the token
through the askpass pipe, never its argv, remote URL, environment or git config.
The Python service suppresses request-path logs; fetch failures log the repo slug,
exit code and scrubbed first stderr line without SHAs. Caddy access logs are off,
but its **error logs can include request URIs**: keep journal access restricted
and redact SHA URLs before sharing diagnostics. Do not enable
git tracing or shell `set -x` while installing credentials.

To rotate: repeat the `systemd-ask-password | tee` command, then
`sudo systemctl restart zab-files`. Never paste the token into a shell command.

Then log out, and close port 22: *SSH to the files host*'s Close, then its read-back, which must
show the 80 and 443 lines alone. Nothing needs port 22 until the next SSH step.

## 4. End-to-end check, then wire up the VMs

On your laptop, choose a **private scratch repository in `<org>`** that you can push
to (existing, and readable by the token). Best a dedicated one, used for nothing else, such as
`<org>/zab-files-scratch`: the in-band update's bootstrap (below) needs one anyway, since the
host itself then holds a key that writes to it, and that one is never a participant's. Make
that one with the bootstrap's block, *The scratch repository, in B* (below), before this check:
it takes a repository that is there already only as it makes it. For
this check alone, which you push from your laptop with your own key, your own participant
repository, if you have one
(`<org>/<your slug>`), is a fine one too: this script creates no remote branch and changes
no existing ref. It only adds one uniquely named synthetic turn ref, under
`refs/zab/turns/selftest/`, which is no branch, so a clone doesn't fetch it. No `gh`
installation or login is required. Push with your GitHub SSH key. `--org` names the organization
of §3 and `--url` your host; both are required. The snapshot comes back only from a server
that serves `<org>`. Each form is a block of its own, since its push may ask for something, such
as your key's passphrase:

```bash
./workshop/files/selftest.sh YOUR_SCRATCH_REPO_SLUG --org <org> --url https://<host> --push-url git@github.com:<org>/YOUR_SCRATCH_REPO_SLUG.git
```

Or over HTTPS, with the credentials git has stored for it:

```bash
./workshop/files/selftest.sh YOUR_SCRATCH_REPO_SLUG --org <org> --url https://<host>
```

- **Your key's passphrase.** In a terminal with BOOTSTRAP §2.1's agent, which holds `zab-deployer`
  alone, ssh offers that key first. It is not on your GitHub account, so ssh goes on to your
  usual GitHub key, which may ask for its passphrase.
- **`Repository not found`** from the push (`remote: Repository not found.` over HTTPS,
  `ERROR: Repository not found.` over SSH): GitHub refused it. The credentials the push used
  can't see this private repository, or no repository has that name: GitHub answers both alike.
  Over HTTPS, that is whatever credentials git has stored, perhaps another account's: the HTTPS
  form can fail this way where the SSH form passes.

Expected: `PASS: snapshot file served; branch SHA, tracked auth.json and traversal
return 404`. The branch SHA is an ancestor present in the fetched history but
not a turn tip. `auth.json` contains only a synthetic denylist decoy. Before pushing,
the script probes the [repository API](https://docs.github.com/en/rest/repos/repos#get-a-repository)
anonymously: public (200) or unverifiable (for example, 403 rate limit) responses
are refused; 404 permits the authenticated git push. A missing repository also
returns 404, but its push then fails. Thus a successful push and snapshot read
exercise the server's access to a repository unavailable anonymously.
New snapshots wait out the five-second success cooldown; 60-second failed-repo
backoff or the new-mirror budget can still return 503. The test makes at most 12
HTTP attempts, with six-second retry delays and a 40-second timeout per request.
To remove the synthetic ref later, use its printed name:
`git push git@github.com:<org>/YOUR_SCRATCH_REPO_SLUG.git :refs/zab/turns/selftest/PRINTED_NUMBER`.
The offline suite runs only the local-bare-repository tests, not this live push. A `FAIL:
snapshot content unavailable or incorrect` after a push that went through is most often a server
that serves another organization than `--org`: its journal's `serving the repositories of …`
line (§3) names the one it serves.

**Wire up the VMs.** Each workshop's entry in the admin server's `admin.toml` names this host as
`refserve_url`, `https://<host>`, and `<org>` as `github_org` (BOOTSTRAP §7.2). Every `!rollout`
writes both into each VM's bridge configuration: `push_config.py --refserve-url` as `[render]
refserve_url`, and `--refserve-owner` as `[render] refserve_owner`, the organization whose
repositories get snapshots (#693). A hand run of `push_config.py` passes both
([`workshop/admin/README.md`](../admin/README.md), at its top). The bridge then
pushes `refs/zab/turns/<session-uuid>/<turn-id>` with each repository's deploy key, and links the
turn's files here. Check one real file link from a completed bot turn, after the first rollout.

## Operations and bounds

- Cache: `/var/cache/zab-files/<repo>.git`, no worktrees. Fetch only when a requested
  SHA is not a known turn tip; a missing path in a known snapshot never fetches.
  Fetches use the atomic, pruning turn-ref refspec. Only fetches lock per repo;
  cached readers proceed during network work. Each repository has its own lock,
  without hash collisions. At most eight distinct unknown tips per repository are admitted; requests for the same tip share one wait;
  a fetch started after their arrival answers the whole waiting group, even when
  their SHA remains unknown. Failed new mirrors leave no lock-map entry. Existing
  mirrors retain their gate/start time; these entries grow only with the mirror cache.
  Repository names accept ASCII
  letters, digits, `_`, `-` and `.` (1–100 characters, except `.` and `..`);
  lowercase names key the cache, throttle and repository gate. Filename deny rules
  apply to blobs' full paths; directories use only the directory deny rules.
- Successful fetches wait out a 5-second per-repo cooldown before fetching a new
  tip; a failed one puts the next off for a minute, or for as long as it took. Failed
  first fetches remove the new mirror. New mirrors have a separate 60-attempt rolling-minute budget (enough
  for an initial 35-person burst); existing mirrors have no global fetch cap.
  New mirrors are refused if expiring fetch history has reached 256 entries;
  existing mirrors can still refresh. Budget, history, negative-cache and fetch
  queue refusals log the repo and reason, never the SHA. They return 503 (*A repository the
  server is behind on*, below); cached files remain usable.
- Cached tips prune on the next successful fetch for an unknown SHA. Deleted
  remote refs and cached browser content are not revoked immediately. `zab share --revoke` of
  an answer's link (#1596) relies on it: it deletes the turn refs at the link's commit on
  GitHub, then requests `/<repo>/<random 40 hex>/`, an unknown SHA, whose fetch prunes them,
  and the link answers 404 from then on. While that fetch is put off after a failed one, or a long
  one is under way, the request answers 503, which `zab share` says, and the link opens until the
  next one.
- **What one repository's fetch or folder listing takes isn't bounded** (decided Dec 23, #1599; the
  figures are in `docs/DECISIONS.md`). A fetch reads whole each commit at a ref it brings, so enough
  very large ones would pass the unit's `MemoryMax=1G`, and a listing is as long as its folder. Only
  someone who can push to a participant's repository can make either.
- **Deleted and transferred repositories** (#714). A request for a snapshot already mirrored
  never asks GitHub, so the service checks: every hour, the first time 5 minutes after it
  starts, it looks up each mirrored repository with the REST API and its token, read afresh
  each time. It removes a mirror when its repository is gone, so the mirror of a repository
  deleted or transferred goes within about 65 minutes, and that repository's links answer 404
  from then on. Gone means all of these:
  - GitHub answers 404 for `<org>/<repo>`, or redirects it to a repository of another
    owner (a transfer; a rename within `<org>` is not gone, and its links keep working);
  - then the token lists the organization's private repositories, and reads another of them
    afresh: a 404 from a token that reads nothing private is not taken for a deletion;
  - then GitHub answers 404 for it again, and the listing didn't show it.

  So no failure removes a mirror: no answer, a 5xx, a rate limit, an outage, a token expired or
  revoked (401) or refused (403) all leave it as it is, and so does a 200 that doesn't name the
  repository's owner. A check that would remove more than 3 mirrors as gone, or a quarter of them
  if that is more, removes none, and names them (`kept …`): that looks like a token narrowed to
  some repositories. The listing is read page by page, up to 5,000 repositories. The first check of a mirror fetches it again, from the repository's name
  on GitHub now (a renamed one's new name), which prunes its turn refs to the repository's own,
  then writes the repository's GitHub ID into it (`zab-github-id`): a repository deleted and
  made again under its name before that check, renamed or not, keeps none of the old one's
  snapshots. A repository found under another ID later is a new one
  with the old one's name, and the old one's mirror goes. So the first check after this
  release's deploy fetches every mirror once. Each check logs one line, `gone check: <n> mirrors, … removed
  <repos>`, and each removal `mirror removed repo=<repo>: <why>`.

  **Removing one mirror at once,** say for a deletion request (ORGANIZERS §5.9), or one a check
  kept (`kept …`, above): on the host (*SSH to the files host*, below), with the repository's
  name as in its links. **In a path typed by hand the name is in lower case,** as the host's
  directories have it: `purge` takes `Alice` for `alice`, but `ls` says `No such file or directory`
  of `Alice.git` whatever is left.
  It is safe while the service runs. Run it once the repository is deleted
  or transferred: before that, the next request for one of its snapshots fetches the repository
  again, unless it was renamed on GitHub since, which is fetched by its new name alone.
  Its outcome goes to the journal too (`journalctl -t zab-files`), and sudo's own log
  records the command (`journalctl _COMM=sudo`). Then check that a link of it answers `Not
  found`, which doesn't say that every file is gone from the disk. When some couldn't be deleted,
  `purge`'s line ends with `; still on the disk: <paths>`, and it exits 1 (#1606): they are in
  `<repo>.git.gone`, which no link reaches, or still in `<repo>.git`. Run it again, which tries
  both again (its line may then begin `no mirror of <repo>`), until it names nothing. A
  `<repo>.git` may also be a new mirror, which a request made meanwhile while the repository is
  on GitHub. It exits 1 too when it can't look: `whether a mirror of <repo> is left isn't known:
  <why>`. For a deletion request, look with the last command here too: both must be missing.

  ```bash
  sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
    /opt/zab-files/workshop/files/server.py purge <repo>
  # mirror removed repo=<repo>: purged by hand
  # removed mirror of <repo>     (or this line alone: no mirror of <repo>)
  sudo ls -d /var/cache/zab-files/<repo>.git /var/cache/zab-files/<repo>.git.gone
  # ls: cannot access '…': No such file or directory     (once for each of the two)
  ```
- At most 32 handler threads, eight blob responses and two concurrent fetches.
  Fetch/lock/cooldown waits do not consume response slots. Admission waits up
  to 35 seconds before creating a thread, with a 64-connection listen backlog to
  absorb bursts; only timeout returns 503. Response-slot waits also time out at
  35 seconds; load-shedding 503s are logged without request URLs. Unknown-tip
  repository gates cap distinct unknown-tip groups at eight per repo and 32 globally; each group has
  a thread of its own, beside the handlers', which fetches for it.
  Any number of admitted HTTP requests for the same tip share that group's result,
  so a room can open a new snapshot together. Groups wait up to 35 seconds through
  a slow fetch or cooldown, which goes on without them; the 32-handler cap still bounds actual HTTP requests. Excess requests and wait exhaustion
  return logged 503s, not false missing-file responses. New-mirror fetch-pool timeouts undo their history/backoff/budget reservation. Git subprocesses fit below
  the service task limit. Responses write 256 KiB chunks, each with a 40-second
  socket timeout and a progress deadline of max(40 seconds, bytes already sent / 64 KiB per second).
  A write failure closes the partial response; it never appends a second 404.
  Git gets SIGTERM after 30 seconds, but for a mirror's fetch (next item), and a 5-second
  grace before group SIGKILL;
  stale Git lock files older than 35 seconds are cleaned before the next fetch.
  Automatic GC stays attached. The maximum blob is 32 MiB (larger returns 404). A commit read
  before a response slot, for a snapshot's date or a share's limit, is 256 KiB at most, its
  header read first, and its parents are never read: a larger one, or a tag at its ref, returns
  404 for a snapshot and ends a share at once (*An answer's link ends*, *For a time*). The date
  and the limit are kept in memory for the last 4,096 commits read, about a megabyte, and read
  again after a restart (#1599, #1600). Whether a commit is served is never kept: each request
  reads the refs and the record of revocations.
  The mirrors are never evicted: *A full disk*, below.
- **A repository the server is behind on** (#2022). git keeps nothing of a fetch that is cut off,
  and the next one starts over, so a mirror's fetch may take 15 minutes. Its visitors wait 35
  seconds at most, then get a 503 with `Retry-After: 60`: `This link can't be opened yet: the server
  is still fetching its repository from GitHub, or can't fetch it just now. Try again in a few
  minutes.` The fetch goes on without them. Once it is past 30 seconds, the repository's new links
  answer that at once; the links it has go on opening, and shares are revoked as at any time.
  - **The same 503** answers a new link whenever the server hasn't been able to ask GitHub: the
    fetch failed (GitHub out of reach, the token expired), was cut off, or was put off by a limit
    above; and when git was cut off reading the server's own copy. The plain 404 says that GitHub
    was asked: it doesn't have the commit at a ref served here, or it answered `not found` for the
    repository; or that the server couldn't read its own copy.
  - **One fetch at a time may take more than 30 seconds.** Another repository's that needs more is
    cut off then (`another long fetch is under way`), and starts over at a visit a minute later at
    the earliest. So any other fetch holds the second of the two places for about 30 seconds at
    most. With several slow repositories at once, a visitor of a small one may still get the 503.
  - **A fetch that has brought nothing in 5 minutes** is cut off (`nothing arrived in 300 s`), since
    GitHub, or the connection, is silent; one that goes silent in the middle of a download still has
    its 15 minutes.
  - **What a long fetch brings is minutes old:** an answer's link opens from it, but a share is
    taken only after the next request's own fetch, which is quick. An answer's link revoked
    meanwhile (`zab share --revoke`) opens until the fetch after it, for which `zab share` says to
    run it again. A deployer's `unshare-answer` (*An answer's link*, below) stops at once an answer
    that the mirror has; for one that a fetch is still bringing, run it after that fetch has ended.
  - **An hourly check's own fetch is cut off after 30 seconds** (`an hourly check waits no longer`),
    since the check goes from repository to repository. A slow repository is caught up by the fetch
    that a visitor to a new link starts; until then a live link moved on GitHub alone stays where it
    is. A check keeps, until the next one, the mirror of a gone repository whose fetch is under way
    (`mirror kept repo=<repo>: its fetch is busy`).
  - **What a cut fetch had downloaded is removed** at its end, before the next one, and when the
    service starts: `partial downloads removed repo=<repo>: <n> MiB`. So is what a cut copy of a share
    left in its store, at the copy's end and at the service's start.
- **What the admins are told** (#2022). `https://<host>/_zab/health.json` answers anyone `{"version":
  1, "free_gib": <n>, "failing": <n>}`: the disk's free space in whole GiB, and how many
  repositories' fetches have all failed for ten minutes or more (until one succeeds, or a day
  passes with none tried; forgotten at a restart). It names no repository: the journal does. An
  admin server whose `files_host_url` is this host reads it every 10 minutes: its bot says in its
  channel, topic `files host`, when less than 5 GiB is free, again when less than 2 is, and when
  more repositories can't be fetched than 10 minutes before, and `!version` ends the host's line
  with both numbers (ADMIN §2.2). The journal's `fetch failed repo=<repo> exit=<…>: <why>` says
  what to do:
  - `less than the 2048 MiB kept free`: *A full disk*, below.
  - `cut off after 900 s`: *A repository too large to fetch*, below.
  - `another long fetch is under way`: a visit after that one ends fetches it.
  - `nothing arrived in 300 s`: GitHub or the connection was silent: a visit after a few minutes
    tries again.
  - `Could not resolve host`, or another error of the connection: the host's network or GitHub: wait.
  - Every repository at once while GitHub is up: the token, §3, *To rotate*.

  A repository that GitHub answers `not found` for isn't counted. Nor is a fetch that ends with
  `an hourly check waits no longer`: nothing is to be done, since a visitor's fetch may take longer.
  The number falls once a link of the repository is opened and fetched.
- **A full disk** (#2022). With less than 2 GiB free, no fetch starts, and one past its 30 seconds is
  cut off, nor is a new share copied from the mirror into its store: every repository's new links
  answer the 503 above, the links the host has go on opening, and the journal says, at each try:

  ```text
  fetch failed repo=<repo> exit=timeout/error: 1130 MiB free on the disk, less than the 2048 MiB kept free: …
  share not taken repo=<repo>: 1130 MiB free on the disk, less than the 2048 MiB kept free: …
  ```

  An update of the host stops too, while it tests the staged server, which fetches as this one does.
  On the host (*SSH to the files host*, below), see what takes the space:

  ```bash
  df -h /var/cache/zab-files
  # Filesystem      Size  Used Avail Use% Mounted on
  # /dev/root        29G   28G  1.2G  97% /
  sudo sh -c 'du -sh /var/cache/zab-files/*.git /var/lib/zab-files/shares/*.git | sort -h | tail -5'
  # 2.9G    /var/cache/zab-files/<repo>.git     (the largest last)
  sudo journalctl --disk-usage
  # Archived and active journals take up 1.4G in the file system.
  ```

  Then, in this order, until `df -h` shows 8G free or more (the admins' bot warns of the disk again
  only once 7 GiB are free, and `df -h` rounds up):

  1. **What cut fetches left** needs nothing by hand on this release: the service removes it at a
     fetch's end, before the next one, and at its start. Never remove it by its age here, since the
     fetch that writes it may go on for 15 minutes. On a host of a release before #2022's change,
     nothing removes it, and no fetch runs for more than 35 seconds: remove what is older than 5
     minutes. The service runs on, and the links it has go on opening:

     ```bash
     [ "$(grep -c DISK_RESERVE /opt/zab-files/workshop/files/server.py)" = 0 ] &&
       sudo find /var/cache/zab-files -xdev -type f -path '*.git/objects/*' \
         \( -name 'tmp_pack_*' -o -name 'tmp_obj_*' -o -name 'tmp_idx_*' \) -mmin +5 \
         -printf '%s\n' -delete |
       awk '{n++; s+=$1} END {printf "deleted: %d partial files, %.2f GB\n", n, s/1e9}'
     # deleted: 49 partial files, 10.55 GB     (nothing at all: this release)
     df -h --output=size,used,avail,pcent /
     #  Size  Used Avail Use%
     #   29G   19G  9.8G  66%
     ```

  2. **`sudo journalctl --vacuum-size=200M`** shortens the system's journal.
     `# Vacuuming done, freed 1.2G of archived journals from /var/log/journal/….`

  **Don't `purge` a mirror to make room.** Its links would open again only once one fetch had brought
  all of it back, within 15 minutes and with its own size and 2 GiB more free, and never for a
  repository renamed on GitHub since, which is fetched by its new name alone. Never remove anything
  of `/var/lib/zab-files/shares` by hand: it is the only copy of the share links' files.

  3. **Grow the disk.** The service runs on: rehearsed on a test host, it took 14 seconds, and links
     opened throughout. A disk can't be made smaller again. On your laptop, in the shell of *Find the
     host's group* (*SSH to the files host*, below), with the new size in GiB, 60 say:

     ```bash
     N=<size>
     FV=$(aws ec2 describe-volumes --profile "$P" --region "$FR" \
       --filters Name=attachment.instance-id,Values="$FI" --query 'Volumes[].VolumeId' --output text)
     [[ $FV =~ ^vol-[0-9a-f]+$ ]] && AWS_PAGER= aws ec2 modify-volume --profile "$P" --region "$FR" \
       --volume-id "$FV" --size "$N" --output text \
       --query 'VolumeModification.[OriginalSize,TargetSize]' &&
       for i in $(seq 60); do
         S=$(aws ec2 describe-volumes-modifications --profile "$P" --region "$FR" \
           --volume-ids "$FV" --query 'VolumesModifications[0].ModificationState' --output text)
         case $S in optimizing|completed) break ;; esac; sleep 5
       done && echo "$S"
     # 30      60
     # optimizing     (or completed; anything else: not grown, and nothing below to do yet)
     ```

     Then on the host. It finds the partition of `/`, waits until the host sees the new size, and
     changes nothing unless it does and the file system is ext4. It may be run again:

     ```bash
     N=<size>
     part=$(readlink -f "/sys/dev/block/$(findmnt -no MAJ:MIN / | tr -d ' ')"); disk=$(dirname "$part")
     seen() { [ $(($(cat "$disk/size") / 2097152)) -ge "$N" ]; }
     for i in $(seq 30); do seen && break; sleep 2; done
     seen && [ "$(findmnt -no FSTYPE /)" = ext4 ] && {
       sudo env TMPDIR=/run growpart "/dev/$(basename "$disk")" "$(cat "$part/partition")"
       [ $? -le 1 ]     # 1: the partition has the size already
     } && sudo resize2fs "/dev/$(basename "$part")" ||
       echo "not grown: the host doesn't see $N GiB, or a step above failed"
     # CHANGED: partition=1 start=… old: size=… end=… new: size=… end=…
     # … The filesystem on /dev/… is now … (4k) blocks long.
     df -h --output=size,used,avail,pcent /; systemctl is-active zab-files caddy
     #  Size  Used Avail Use%
     #   58G   19G   39G  33%
     # active
     # active
     ```
- **A repository too large to fetch** (#2022): one whose fetch doesn't end in 15 minutes. Its new
  links go on answering the 503, and the journal says, at each try:

  ```text
  fetch failed repo=<repo> exit=timeout/error: cut off after 900 s: …
  ```

  1. **Look whether it is that repository or the network:** `sudo journalctl -u zab-files --since
     '1 hour ago' -o cat | grep 'fetch failed'`. Several repositories cut off, `Could not resolve
     host`, or `nothing arrived in 300 s`, is the host's network or GitHub: wait (for one repository
     alone, each time: GitHub needs longer than that to prepare it, so go on with step 2).
  2. **Find the answers whose snapshots are large,** on a machine whose `gh` reads the repository:

     ```bash
     R=<org>/<repo>
     gh api "repos/$R/git/matching-refs/zab/turns/" --paginate --jq '.[]|.object.sha+" "+.ref' |
       while read -r sha ref; do
         gh api "repos/$R/git/trees/$sha?recursive=1" --jq \
           "\"\([.tree[].size // 0] | add / 1048576 | floor) MiB $sha $ref\"" </dev/null
       done | sort -n | tail -3
     # 412 MiB <commit> refs/zab/turns/<session>/<turn>     (the largest last)
     ```

  3. **Have the participant's agent save what those answers alone hold.** An answer's snapshot can
     hold untracked files and uncommitted changes, which are on no branch, and revoking its link
     deletes its only refs, on GitHub and in the topic's checkout: that can remove the last copy.
     There, `git diff --name-status --no-renames --diff-filter=AMT HEAD <commit>` lists the snapshot's
     files that the branch hasn't (`A`), or has otherwise (`M`, `T`); the agent commits or copies
     those still wanted. (`bad object`: that checkout hasn't the snapshot; `git fetch origin <its
     ref, from step 2>` first.)
  4. **Then have it revoke those answers' links,** with `zab share --revoke '<link>'` for each, whose
     link is `https://<host>/<repo>/<commit>/`, or `zab share --revoke-answers` for every answer's
     (then step 3 for every answer). The next fetch leaves their files out (up to 15 minutes after
     the last one was cut off, or at the next visit after `sudo systemctl restart zab-files`).
- Troubleshoot with `sudo journalctl -u zab-files -u caddy --since '10 minutes ago'`.
  Failed GitHub fetches identify the repo, exit code and first stderr line with
  known token formats and SHA strings scrubbed. GitHub's `not found` returns 404, any other
  failure 503 (*A repository the server is behind on*, above);
  examine token approval/expiry with your admin access, never print the token.
- Update the code, its libraries and the unit with *Updating a running server* (below), never
  in place; on a host bootstrapped for in-band updates, with `!upgrade-files`, and by hand only
  for break-glass, which begins as that section's paragraph *On a host bootstrapped already*
  says. A changed `Caddyfile` is installed on its own, after that update, with your `<host>`
  in place of the shipped `files.mathagents.org`, as §2 installed it. The update's step 8 has
  closed port 22: open it again for this (*SSH to the files host*), and close it after.

  ```bash
  FILES_HOST=<host>; C=$(mktemp -d)
  sed "s/^files\.mathagents\.org {/$FILES_HOST {/" /opt/zab-files/workshop/files/Caddyfile > "$C/Caddyfile" &&
    sudo caddy validate --config "$C/Caddyfile" &&
    sudo install -m 0644 "$C/Caddyfile" /etc/caddy/Caddyfile &&
    sudo systemctl restart caddy
  rm -r "$C"
  ```

  A cache can be discarded while the service is stopped; misses rebuild it.
  Service state is the mirrors and the share store (*Share links*, below), which isn't a cache:
  don't discard it. No participant VM or roster state lives here.

Offline validation from the repository root:
`uv run pytest tests/workshop/files -q`. These tests use local `file://` bare
repositories; the production command has no remote URL override.

## Library updates

Ubuntu 24.04's unattended-upgrades runs once a day, and needrestart then restarts every service
that maps a library the upgrade replaced (#1186). On this host that could cut an update: the
update helper's run (`zab-files-update`, about 12 minutes for an update), or `zab-files` during
the checks after a switch, which a restart could fail, and the update roll back.

- **needrestart's drop-in.** `/etc/needrestart/conf.d/zab.conf`, root's 0644, from
  `workshop/adminserver/files-host/needrestart.conf`: needrestart restarts no unit of the files
  service (`zab-files`, `zab-files-update`, the staged server, a first install), and every other
  one as before, a direct-mode waker's (`zab-waker`) included, which takes no update up itself.
  - **Who installs it:** the in-band update's bootstrap, from the running release's copy (its
    step 5), and before its first install too, from the release it installs, so that
    needrestart cuts none of that install's units. The helper can't: its sandbox, fixed at the
    bootstrap, writes no file of `/etc` but the units'.
  - **Who removes it:** the bootstrap's block, whenever the running release has no
    `needrestart.conf` (after a first install that left the release before running, say), and
    the update by hand's *Rollback*. A release without the file takes no update up itself, and
    with the drop-in nothing would restart `zab-files`.
  - **A host bootstrapped before** a release with the file keeps none: needrestart may then
    restart `zab-files` and the helper's run itself after the daily upgrade, which matters only
    for an update under way at that moment. `apt-daily-upgrade.timer` starts the upgrade
    between 06:00 and about 07:00 of the host's clock, UTC on Ubuntu's EC2 images, and it runs
    some minutes. After a boot that missed it, it starts within the boot's first hour
    (`Persistent=true`, and the timer's 60-minute random delay applies to that catch-up too).
    An update takes about 12 minutes. So on such a host, don't apply an `!upgrade-files` from
    05:45 to 07:30 of its clock, nor in the first 90 minutes after a boot unless the upgrade
    has run since: `sudo journalctl -b -u apt-daily-upgrade.service | grep -c Finished` prints
    1 or more then. An update cut all the same is put right by the helper's next run, which
    recovers a cut switch or rolls it back.
- **`zab-files` takes an update up itself.** Every 10 minutes it reads its own mappings
  (`/proc/self/maps`) as needrestart's library check reads a process's. Once its interpreter, or
  a file it maps executable, was replaced since it started, it waits for a quiet moment: no
  update under way (the helper's status names no run in progress, and no switch or rollback is
  marked). Then it stops taking requests, lets those in flight end, about a minute at most
  under full load (30 seconds once it takes no more), and exits
  with 75 (EX_TEMPFAIL). systemd starts it again 5 seconds later (`Restart=on-failure`), on the
  new files: Caddy answers 502 for those seconds. Its journal says why, `library update:
  /usr/lib/…/libssl.so.3 was replaced since the start: the server restarts`
  (`sudo journalctl -u zab-files | grep 'library update'`). A switch restarts it anyway.
- **A restart loop can't come of it:** the mappings needrestart leaves out (temporary files,
  JIT code, devices) are left out here too, and the service restarts at most once an hour for
  the same files (`/var/lib/zab-files/refreshed.json` keeps the last restart's), saying so
  once.
- **`zab-files-update`** is a new process at each run, every minute, so the next run after an
  upgrade runs on the new files. A run under way, an update's included, keeps what it loaded
  until it ends.
- **Why the service looks at itself:** the helper's sandbox hides other users' processes
  (`ProtectProc=invisible`) and keeps no `CAP_SYS_PTRACE`, so it can read none of `zab-files`'
  mappings, nor could needrestart run there; a process may always read its own.

## Share links

`zab share PATH…` on a VM (SPEC §10.7, #710) commits only those files or folders, with a random
nonce of 256 bits in the commit's message, and pushes it to `refs/zab/shares/<name>` of the
participant's repository. Its link is `https://<host>/<repo>/<sha>/…`, as a snapshot's; the
nonce makes the commit, and so the link, unguessable even to someone who knows the files. It is
served as a snapshot is: the denylist applies again, and the listing of its root shows only what
was shared. `zab share` opens its link once after the push, which is when the server takes its
copy.

**The server's own copy.** A mirror fetches `refs/zab/shares/*` with the turns. A share is
served from the **share store**, `/var/lib/zab-files/shares/<repo>.git` (the unit's
`StateDirectory`), one bare repository per participant's repository, apart from the mirrors in
`/var/cache/zab-files`. The first request for a share, after a fetch that began after it and
succeeded, copies the share there, under its commit (`refs/zab/shares/<sha>`, its names on
GitHub in `zab-share-names`), with its repository's GitHub ID (`zab-share-ids`), looked up
first: without the ID (no token, no answer from GitHub) the share isn't taken, and its request
answers 503, which `zab share` retries. A repository made again under the name, with a share of
the same name, takes nothing from one kept. So a share keeps working after its VM ends, after
the workshop, and after its repository is deleted or transferred, which removes only the mirror
(*Operations and bounds*): until it is revoked, or, made for a time, until its end (*For a
time*, below). **The share store is not backed up.** A host
lost, or the store discarded, loses every share whose repository is gone; and with the record
of revocations gone too, every share revoked by hand whose ref is still on GitHub comes back
with its next request, as does every other share whose ref is still there.

**For a time** (#1595). `zab share --days N PATH…`, which the agent runs when the participant
asks for a time limit, writes a line `Days: N` (1 to 3650) in the share's commit's message,
beside its nonce. The server reads it with the commit's date, once, and serves the share until N
days after that date, as it serves an answer's snapshot for `ZAB_FILES_SNAPSHOT_DAYS` (*An answer's
link ends*, above): its responses carry `Expires: <its end>`, a `max-age` of the seconds left
and `must-revalidate`. From then on every URL of the share answers 410, with a page of its own: the share link
has ended, and to get a link again, ask the participant for a new share link; it says nothing
of where the files are, since a share outlives its repository. A message with two such lines,
or one out of range, ends the share at once. So does a share whose commit is over 256 KiB, or
anything but a commit at its ref, whose message the server then doesn't read: `zab share`
refuses a message over 128 KiB, so no share it makes comes
near that, and only one pushed by hand loses its link. `zab share --live` makes no version with
a limit; a live ref pushed by hand at a share made for a time leads to that share, and so to its
410 from its end on (#1600). A revocation still answers the plain
404, before anything else. A share
without the line is served until it is revoked, whatever its commit's date, and `shares` (*By
hand*, below) shows the end of one with it, after its date: `…+00:00, ends 2027-01-18T16:40:12+00:00`,
or `ends after 9999-12-31T23:59:59+00:00` for an end past the year 9999; for a share over
256 KiB, `(over 256 KiB, or not a commit: not read)` in place of its date.
- **Old and new together.** `zab share --days` gives its link only when its first opening
  answers with that `Expires`, the share's end. A server before #1595 sends none, and would
  serve the share until it is revoked, so the share is withdrawn, no link is given, and the run
  says to share without `--days` only if the participant agrees; that server's copy, whose
  link nobody has, goes at its next check. A VM's `zab share` before #1595 has no `--days`. So update this host first
  (`!upgrade-files`), then roll the release out to the VMs.
- **A rollback** to a release before #1595, by hand (*Rollback*, below), serves a share made
  for a time until it is revoked. Before one, list them, `server.py shares`' lines with `, ends `
  (*By hand*, below), and revoke each with `server.py unshare <repo> '<its link>'`. The helper's
  own rollback puts back the release that ran before its update: from the first update after
  this release's on, that one ends shares too; during the update that installs this release,
  no VM makes a share for a time yet, when the VMs get the release after this host.

**Revoked** (bounds): a share is looked up by the GitHub ID recorded with it
(`/repositories/<id>`, which follows a rename and never names a new repository that took the
name). When that repository exists and has no share ref at the share's commit (`git ls-remote`
of its name now), the share is revoked: its ref deleted from the store, its objects pruned, and
its commit recorded in the store's `zab-revoked`, so that no later fetch takes it again.
- `zab share --revoke` deletes the ref on GitHub, then asks the server to check that share at
  once (`POST /_zab/recheck/<repo>/<sha>`, each share once every 10 seconds), so its link
  answers 404 within seconds. The check lists the repository's refs first (`git ls-remote`, no
  API call, 3,600 listings an hour in all). A share whose ref is listed is `kept`, at no other
  cost, so someone holding the link and asking every 10 seconds spends nothing that its owner's
  revocation needs (#1219), while the repository's listings last (*Limits*, below). When the ref is gone, every share and live link of the repository is
  checked by its ID, on the **revocations' budget**: 120 an hour in all, at most 30 of them for
  one repository, so that the holder of one link can't spend the others'. Refs that can't be
  listed (a renamed repository, or the hour's listings spent) are checked the same way on the
  **rechecks' budget**, also 120 an hour in all and 30 for one repository. The check answers
  `revoked` or `kept`, or a 503 when GitHub doesn't say (no token, no answer, a limit): never
  `kept` for a share it couldn't decide.
- The hourly check (*Operations and bounds*) checks every share too: a ref deleted any other way
  goes within about 65 minutes, or once GitHub answers again. It also deletes again the store's
  ref of a share or link recorded revoked whose deletion failed, a lock left in the store say,
  whatever GitHub has (#1287): revoked, it was never served, but its files stayed on disk. A
  repository whose store can't be checked (a lock of another user's, say) is logged, `share check
  failed repo=<repo>: …`, and the others are checked all the same (#1606).
- A repository that is gone, or transferred to another owner, revokes nothing; nor does a
  failure, an outage or a bad token, as for the mirrors.
- A browser that has opened a share keeps it: a share's content responses are immutable for a
  year.
- A revoked share's URL answers 404 at once, without the fetch an unknown commit's request
  makes, so `zab share --revoke`'s probes of a live link's versions no longer wait out the
  repository's 5 seconds between fetches each (#1287).
- **An answer's link** (#1596) isn't a share, and has no recheck: `zab share --revoke <its
  link>` deletes the turn refs at its commit on GitHub, and `--revoke-answers` every turn ref of
  the repository; the next fetch of the mirror prunes them (*Operations and bounds*), and the
  snapshot then answers the plain 404, as a revoked share does. The repository's share links
  and live links are unchanged. The agent's tool leaves no record here: a turn ref pushed again
  at the same commit would be served again. A deployer's `unshare-answer` or `unshare-answers`
  (*By hand*, below) does record the commit, as a revoked share's is recorded, and its 404 then
  holds whatever names the commit.
- **The record**, `zab-revoked` in the repository's share store, holds a commit or a live link's
  token on each line (#1608). Whatever adds to it, a check or a command by hand, writes it
  whole, under the store's lock: its keys and the new ones go to a file of their own in the
  store, which then replaces the record, with its mode (0600 for a new one). Before the
  command says `revoked`, the system is asked to write all of it to the disk: that file, the
  replacement, and the entry of a store made for it (`os.sync()`, #1606). A disk that fails at
  that moment is reported by the kernel's log (`journalctl -k`), not by the command. So a write cut
  short, by a full disk or a kill, leaves the record as it was, and revokes nothing: a command
  by hand, unless killed, says so (`not revoked: …: its record can't be read or written (a full
  disk, say): try again once it can`), a recheck
  answers 503, and the hourly check says so in the journal (`share check: <n> of repo=<repo> not
  revoked: …`) and tries again at its next run. A deployer's three commands (*By hand*, below)
  run as another user than the owner of the mirrors and the share stores, root included, are
  refused, exit 2, before anything is opened or made (`nothing revoked: the mirrors or the share
  stores are another user's: run it as the files service's user, with sudo -u zab-files`), since a lock, a store or a record of that user's the service couldn't open at the
  mode it makes them, 0600 (#1606). The record is read as
  before, its words split at whitespace: a word that is no commit or token, which an append cut
  short before #1608 could leave, or one with a byte that is no ASCII, revokes nothing, and
  every other word still holds; the next write leaves it out, and puts each key on a line of its
  own. No record at all is no revocation, as in every repository before its first.
- **A record that is there and can't be read** (its permissions, an I/O error, a link that leads
  nowhere, anything but a plain file) stops its repository, since a revoked link would open again
  (#1606): every share, answer and live link of that repository answers 503, `Retry-After: 300`,
  revoked or not, until the record can be read. The other repositories' links are served. The
  journal says so once for each cause, `record of revocations unreadable repo=<repo>: <why>: its
  links answer 503 until it can be read`, and once when it reads again, for 256 repositories at most
  at a time: past them a repository is refused with no line of its own. The hourly check's line
  ends with `; not checked, record unreadable: <repos>`. A deployer's commands revoke nothing
  there, exit 1, with the cause. Look at it with `sudo ls -ld
  /var/lib/zab-files/shares/<repo>.git/zab-revoked`: it is a file of `zab-files`'s, mode 0600.
  Where that is right and the record still can't be read, a directory above it refuses: `sudo namei
  -l` with the same path prints a line for each, with its mode and owner. Only when the file's line
  begins with `-`, a plain file, with the wrong owner or mode, `sudo chown -h
  zab-files:zab-files` of it, then `sudo -u zab-files chmod 600` of it, put it right, at the next
  request. When it begins with anything else (`l`, a link; `d`; `p`), change nothing: root's
  `chown` or `chmod` of a link changes the file it leads to. A link to a file that can be read
  refuses nothing: the host reads that file as the record. **Once the record reads again, have the
  host fetch the repository:** open `https://<host>/<repo>/<40 hex digits of your own>/`, a commit
  nobody has, which answers `Not found` (`This link can't be opened yet`: not fetched, open it again
  in a few minutes). A participant's `zab share --revoke` of an answer's link
  asks the host for that fetch, which it refused meanwhile, so an answer revoked then opens again
  until the next one; step 3 of *Removing a version for good* (*Live links*, below) says how to
  look that it is gone from the mirror. A share or a live link revoked meanwhile opens again until
  the next hourly check that reaches GitHub. **Don't remove the record, nor put an empty
  one in its place:** every link revoked there would open again, an answer's at once, a share's or a live link's while its ref is
  on GitHub. When it is lost for good, leave it as it is, and its repository refused: no procedure
  is written to serve that repository again, since each link once revoked there would have to be
  found first. Open an issue if you need one, with no link in it. **A record that is gone, or empty,
  refuses nothing,** and no line says so: where a repair of the disk, or a copy of the store to
  another, left it so, rename an empty one, then `sudo -u zab-files mkdir
  /var/lib/zab-files/shares/<repo>.git/zab-revoked` has the repository refused again, from the next
  request on, with no restart. The record's loss touches nothing on GitHub.
- **Another part of a store that can't be read** (#1606). git takes a directory of refs that can't
  be listed for an empty one, so a prune would delete the files of every share kept there. While
  one can't be, or a ref's own file can't be read, or the store's `packed-refs` is empty, which git
  never leaves it, no revocation in that repository deletes a file;
  a link it revokes stops all the same. The journal says `share refs unreadable repo=<repo>: <why>:
  no file of a revoked link is deleted until they can be read`, and the hourly check deletes those
  files once every ref can be read. With `refs/zab/shares` closed, the shares there don't open: each answers `Not found`, or
  `This link has ended` when an earlier prune packed its ref. `shares` and `unshare` don't find
  the first kind, a live link's versions too: `unshare` says so, exits 1, and is to be run again
  after the repair. One whose ref is deleted on GitHub meanwhile opens again after the repair,
  until the next hourly check: put the directory right before a deletion request. Meanwhile a
  recheck answers 503 for a link it can't find, and once it has revoked what it could find:
  `zab share --revoke` then says that the server couldn't check the link. A live link whose
  current version is revoked, or can't be found, doesn't move to a newer one until every ref can
  be read.

  An empty `packed-refs` (0 bytes: a failing disk, say) has lost the refs that it held. A share
  still on GitHub is taken again when its link is opened, and a live link at the next hourly check;
  any other answers `Not found`, its files still there. Leave that file as it is, and run no git
  command by hand in that store: once the file is gone or written again, the next prune deletes the
  files of the shares not taken again. **To revoke a share there meanwhile, open its link first:**
  one still on GitHub is taken again, and `unshare` with its link then revokes it, and exits 1 since
  its files stay. Before that it says `no such share`, and the next one to open the link brings the
  share back. No procedure is written to put the lost refs back: open an issue if you need one, with
  no link in it, for the links of a repository gone from GitHub, say, or for files to be deleted.

  When `zab-share-ids` or `zab-share-names` can't be read, no share of the repository is taken,
  and a new one's link answers 503, since writing the file would lose the other shares' entries.
  With the wrong owner or mode, it is put right as the record is (above). One damaged for good, or
  that the disk can't read, is renamed, `sudo -u zab-files mv
  /var/lib/zab-files/shares/<repo>.git/zab-share-ids{,.old}` say: the next share taken writes a new
  one, without the entries of those before it. Neither needs a restart. **Without its name in
  `zab-share-names`, a live link's version stays open when `unshare` revokes the link,** exit 0:
  revoke it by its own link, on its line in `shares <repo>` (its name there is `?`), or every share
  of the repository with `all`. The hourly check gives only the link its name back, never a version.
  Without `zab-share-ids` the hourly check also revokes nothing in that repository, and its line
  ends with `; not checked, record unreadable: <repo> (zab-share-ids: <why>)`. `(zab-share-ids: a
  share without its ID)` says that the file was deleted, or lost lines, since no share is taken
  before its ID is written there. Such a share still opens, and the check never revokes it; nor
  does a participant's `zab share --revoke`, which says that the file server couldn't check it, or
  still served it, until its next check: that check won't revoke it either. `unshare` does (*By
  hand*, below), by the share's link, or `all` for every share of the repository, and the line
  stops once no such share is left. The participant's agent can then share the files again, under
  a new link. A live link that has lost its ID with its share's stays at that version till then.

  When the directory of the stores itself can't be listed, the hourly check checks nothing, and
  its line ends with `; not checked, record unreadable: every repository (their directory:
  <why>)`. To look for what can't be read, which prints nothing when all is well (from `/`, since
  `find` complains of a directory of yours that `zab-files` can't enter; `-L`, since a link
  among the refs is followed, by git as by the service):

  ```bash
  cd / && sudo -u zab-files find -L /var/lib/zab-files/shares \( ! -readable -o -type d ! -executable -o -name packed-refs -empty \)
  ```

**By hand** (a deployer, on the host, *SSH to the files host* below), for an organizer's
request, after `!retire` or once the repository is gone. List a repository's shares, or every
one's without a name: one line each, with the repository, the share's name, its date, its
link's path and the paths shared:

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
  /opt/zab-files/workshop/files/server.py shares <repo>
# <repo>  <name>  2026-11-02T14:03:11+00:00  /<repo>/<sha>/  paper/main.pdf
```

Revoke one at once, by its link, its commit or its name, or `all` of the repository's (a
deletion request, ORGANIZERS §5.9). It is safe while the service runs, and holds even while the
ref is still on GitHub:

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
  /opt/zab-files/workshop/files/server.py unshare <repo> '<link, commit, name, or all>'
# share revoked repo=<repo>: revoked by hand
# revoked <name> (<sha's first 12>) of <repo>
```

It exits 1, with `not revoked: <name> (…) of <repo>: <why>`, for a share it didn't revoke (the
store busy for 35 seconds, or its record or the store itself not to be written, on a full disk
say: *The record*, above), and goes on to the others. Its outcome goes to the journal too, without the commit.
A git lock in the store created more than 35 seconds ago, which only a killed process leaves,
is removed first.
A share revoked whose ref git still couldn't delete, a newer lock's say, is never served, but
its files stay on disk: the command exits 1 then too, with `<name> (…) of <repo>: its ref
couldn't be deleted, so its files stay on disk, never served, until the hourly check deletes
them; …` (#1287). For a deletion request, run `shares <repo>` a minute later: while it lists
that share or live link, run `unshare <repo> '<its link>'` again (by its link, which still
matches it once the rest is gone; a name may not); once `shares` no longer lists it, its ref is
gone. The prune that follows a revocation then removes the share's commit, and its files that
no other share or link of the store holds, unless that prune failed. `sudo -u zab-files git -C
/var/lib/zab-files/shares/<repo>.git cat-file -e <sha>`, with the share's commit, and the
repository's name in lower case (git exits non-zero for a directory that isn't there too: `fatal:
cannot change to …`), exits non-zero
once the commit is gone; a file that another share holds too stays, as that share's. To prune by
hand, first run the `find` above (*Another part of a store that can't be read*), which must print
nothing: git would delete the files of every share whose ref it can't list. Then hold the store's
lock, as the service does, so that no share being taken meanwhile loses its objects: `sudo -u
zab-files flock /var/lib/zab-files/shares/<repo>.git/zab-store-flock git -C
/var/lib/zab-files/shares/<repo>.git gc --prune=now`.

**An answer's link** (#1596), after the VM has ended, has commands of its own.
`unshare-answer <repo> '<link>'` revokes the answer that the link opens, with every other link of
that answer: the whole link as it was posted, `https://<host>/<repo>/<commit>/…`, or its commit
alone, the 40 hex digits that follow `/<repo>/` in it. A link to a source file's line ends in
`#L<line>`, which may stay. Anything else is refused, exit 2, before
anything is read: another repository's link, a live link, a link with a query (`?…`), another
fragment (`#…`), a port, `..`, or a second run of 40 hex digits in it, or one with a quote or a
blank around it (#1606). For a link of the repository's own that is refused so, give its commit. The
command isn't told the host's own name, so it doesn't compare it. `unshare-answers <repo>` revokes every answer the
files host has fetched for the repository, the tips of its mirror's `refs/zab/turns/*` when it
reads them (one that the service fetches as the command runs may be left out: run it again),
less a tag or anything else but a commit of 256 KiB at most, which is no answer's link
(*An answer's link ends*): neither command records one. Each
commit is recorded in the share store's `zab-revoked`, the store made for it if the repository
has none (a directory with its lock and that record alone; the service makes it a bare
repository too when it takes its first share there), and nothing is
deleted: not the turn refs, which stay in the mirror and on GitHub, and nothing on GitHub, since
the command pushes nothing. Every request for the commit, under any of its paths, then answers
the plain 404 at once, even after it is pushed again under another ref. A commit the store
keeps as a share, or as a live link's version, is no answer here: `unshare-answer` refuses it
and names `unshare`, and `unshare-answers` leaves it out and says how many.

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
  /opt/zab-files/workshop/files/server.py unshare-answer <repo> '<link, or its commit>'
# answer revoked repo=<repo>: revoked by hand
# revoked answer (<commit's first 12>) of <repo>
sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
  /opt/zab-files/workshop/files/server.py unshare-answers <repo>
# answer revoked repo=<repo>: revoked by hand     (once for each answer not recorded before)
# revoked <n> answers of <repo>
```

An answer the host hasn't fetched isn't there to revoke: `no such answer of <repo>: the files
host has fetched none at that commit`, exit 1, and nothing is recorded. Opening its link once
makes the host fetch the repository's answers, within its limits (*Operations and bounds*); then
run the command again. While the link answers 503 that fetch may still be under way, for 15 minutes
at most, and the answer opens once it ends (#2022), so run the command after that, then check that
the link answers 404. Either command exits 1, with `not revoked: answer (…) of <repo>: <why>`
(`answers of <repo>` for the second), when the store is busy for 35 seconds (try again), its
record can't be written, or the mirror or the store can't be read, and nothing is recorded. Run as
another user than `zab-files`, root included, either command is refused, exit 2 (*The record*,
above). Its outcome goes to the journal too,
without the commit: `unshare-answer: revoked answer of <repo>`, `unshare-answers: revoked <n>
answers of <repo>`.

**A repository that was renamed** has a mirror and a share store here for each name that its links
carry: run a command of this section, `shares` included, once under each name it has had. Where
another repository has an old name now, its links are in the same store, and `all`, a name or
`unshare-answers` would revoke them too: revoke a share or an answer there by its link. A live
link's link also revokes the versions of the other repository's live link of the same name, if it
has one; its participant's agent can then run `zab share --live` again.

**A rollback** of the host to a release without these two commands, by hand (*Rollback*, below) or
the helper's own, opens such an answer again while its turn ref is on GitHub or in the mirror:
that release reads the record for shares alone (#1606). A release before #1686 also opens the
revoked links of a repository whose record can't be read, where this one answers 503. Before one by
hand, or once one has happened, for each answer revoked: delete on GitHub every `refs/zab/turns/*`
at its commit (`git
ls-remote` of the repository lists each with its commit; the bridge makes one for an answer, and
someone may have pushed another by hand), since one that is left opens it. Then have the host
fetch the repository, as in step 3 of *Removing a version for good* (*Live links*, below), and
look that the mirror has none left:

```bash
sudo -u zab-files git -C /var/cache/zab-files/<repo>.git \
  for-each-ref --format='%(refname)' --points-at <the answer's commit> refs/zab/turns/
# (nothing)
```

A ref that it prints is still on GitHub, or that fetch failed or was put off: delete it there if
it is, and open such a link again after a minute.

## Live links

`zab share --live NAME PATH…` (SPEC §10.7, #1109) gives a **fixed URL that follows the newest
version**, for a dashboard that changes as work goes on. Each run makes a share as `zab share`
does, named `live.<NAME>.<time>`, and points the ref `refs/zab/live/<NAME>/<token>` of the
participant's repository at it. The token, 128 random bits in 32 hex digits, is made at the
name's first run and read back from GitHub at each later one, on any VM: so the link,
`https://<host>/<repo>/live/<token>/` and the path, never changes. Like a share's commit, the
token is the link's capability: no listing shows it, and nothing logs it (`GitError` scrubs it
from git's messages like a commit).

**The endpoint.** `GET /<repo>/live/<token>/<path>` answers **302** to
`/<repo>/<sha>/<path>`, the query dropped, with `Cache-Control: no-store`, so that every request
asks again; the share it leads to keeps its immutable caching. The answer comes from the share
store alone: no request for a token fetches or asks GitHub. A token unknown, revoked, or whose
share is revoked, gets the plain `Not found` that any unknown URL gets, alike in body, headers
and work done.

**The server's copy.** A mirror fetches `refs/zab/live/*` with the turns and the shares. The
share store keeps each live link as `refs/zab/live/<token>`, at its share, which it holds as any
share (*Share links*), with the link's name in `zab-share-names` and its repository's GitHub ID
in `zab-share-ids`. So a live link outlives its VM and its repository, as a share does. A link
moves only to a share on GitHub now, never to another commit, and only while the repository
under the name, looked up at each move, is the one it was first taken from: a repository made
again under the name can't move it, not even to a share of the old one that the store keeps.

**A move** is taken at the new share's first opening (#1112). `zab share --live` pushes the
share, then the live ref at it, then opens the share. The server, which doesn't hold that share
yet, fetches the mirror, and under the same fetch takes the share and moves each live link whose
ref now names it, with one lookup of the repository on GitHub for them all. Only the share's
owner knows its commit before the link leads there, so only the owner's opening moves a link.
Opening a version the store already holds, as anyone with the link can, fetches and moves
nothing. When the repository's ID can't be read, the opening answers 503 and takes nothing, and
the run's retry fetches and moves again. The run moves the live ref only from where it read it,
so a concurrent run's update is never overwritten. A run that never gets the opening's 200 puts
the live ref back where it was, or deletes a first run's, only while it still names its share,
and asks the recheck, before it withdraws the share (#1219): the opening may have moved the link
all the same, and the recheck takes it back (*A move cut short*, below). When another run has
moved the ref on since, the share is kept, since that run may put the link back to it; so is it
when the move's answer was lost, since the move may land yet. A move that GitHub refused for its
lease landed nothing, and its share goes.

**A move cut short** (#1219). The opening takes the share, then points each link at it. A
failure between the two, or between two links (a lock's timeout, a restart), leaves a link on
the version before, or a first run's link nowhere, and the run's retried opening serves the
share the server now holds, without a move. So does a live ref put back where it was after an
opening whose answer never came, which may have moved the link: the bridge's `zab share --live`
does that from #1219's client half (#1284). The next recheck, anyone's, finishes such a move.
A first run's link, which the store doesn't hold yet, has its repository's ID recorded in
`zab-share-ids` before its share is taken, so that its recheck finishes the move even once the
mirror, the one place that named its token, is discarded, as it may be while the service is
stopped; the hourly check then makes that mirror again and takes the link (#1287). A link so
recorded whose ref the fetch shows gone, as a failed run deletes it, is revoked then, as a held
link whose ref is gone.
That happens only when GitHub's ref names a share the server already holds, which only the
owner's opening takes. It runs under the repository's gate, after a fresh fetch, so a listing
taken before the owner pushed and opened a newer version never moves the link back. The
repository is looked up on GitHub, as at any move, and the finish spends the rechecks' budget
(below), since a link that can't move (another repository under the name) is asked about again
at each recheck.

**The recheck**, `POST /_zab/recheck/<repo>/live/<token>`, which the run asks after the opening
and `zab share --revoke` after deleting the link, lists the repository's refs on GitHub (`git
ls-remote`, no API call). While the link's ref is there it answers `live` when the server's link
names the share the ref names, or `kept` when not (that share not opened yet), and asks nothing
more, unless the server already holds that share under a ref it follows
(`refs/zab/shares/<name>`, not a nested one: #1287): then it finishes the move first (above), with
a fetch and one API call (Codex round 1 on #1282). When the ref is gone, every share and live
link of the repository is checked with GitHub, as the hourly check does, and the answer is
`revoked`. It answers 404 when neither the store, with its record of a first run's link not
taken yet (above), nor the mirror knows the token, and then asks nothing, or when only those do
and GitHub no longer has its ref; 503 past a limit, when
GitHub doesn't say, or when git can't read the server's own copy just then; 400 for a malformed
token. A renamed repository's refs can't be listed under the old name, so its recheck checks the
shares by their ID, as for a gone ref.

**Limits.** A move takes no recheck, so no limit of the rechecks' holds it up. Every recheck, a
share's or a live link's, lists the refs at most once every 10 seconds for each share or token,
3,600 times an hour in all, and 900 of those for one repository (#1287). Those caps count the
listing each recheck makes first; a check by ID, when a ref is gone or can't be listed, lists
again on its own budget, below (Codex round 4 on #1332). While the ref is listed, it spends
nothing more, unless it
finishes a move or tries to. A revocation, a recheck that finds the ref gone, spends the
**revocations' budget**: 120 an hour in all, at most 30 of them for one repository (#1219). Only
the owner can delete a ref, and the revocation takes every share of the repository whose ref is
gone, so their later rechecks answer 404 and spend nothing. Someone holding a share or live link
and asking its rechecks every 10 seconds therefore spends none of that budget, and no API call
but a finish's, and nothing of what the owner's moves at their opening, or revocations, need
while the refs can be listed; an opening may still wait, 35 seconds at most, for a finish that
holds the repository's gate (Codex round 6 on #1282), and a finish that makes a discarded mirror
again spends one of the 60 new mirrors' fetches a minute, which every request that makes one
shares (Codex round 7 on #1282). The **rechecks' budget**, also 120 an
hour and 30 for one repository, is left to rechecks whose refs can't be listed and to moves
finished at the recheck, tried ones included. Residual:
- A link whose ref names a share the server holds but can't move it to (another repository
  under the name pushed that ref) spends that budget, a fetch and an API call at each recheck,
  and can so hold up the finish of another move cut short in its repository until the hourly
  check (Codex round 4 on #1282).
- Someone holding one live link knows its token and, from its redirects, each version's
  commit: with ten versions, eleven keys, a recheck of each every 10 seconds spends its
  repository's 900 listings in about 14 minutes (#1287 caps them; before, it spent the hour's
  3,600 for every repository in about 55). That repository's live recheck then answers 503,
  which `zab share --revoke` asks alone for 11 seconds, past a token's 10, then each version's
  own recheck too, the link's current target first. A share's recheck is checked by its
  repository's ID on the rechecks' budget, whose 30 for that repository the same person can
  spend too; that repository's revocations then wait for the hourly check. The caps bound what
  one repository takes, a quarter of either hour's budget; they reserve nothing for the others,
  so floods in four repositories, or lighter ones in more, still spend the 3,600 listings or the
  120 rechecks for every repository (Codex round 1 on #1332).
- A renamed repository's refs can't be listed under its old name, so every recheck of its links,
  a holder's and the owner's revocation alike, spends the rechecks' budget, which a holder can
  spend first; the revocation then waits for the hourly check (Codex round 2 on #1280).
- Once a new repository has the name of one that is gone, rechecks of the gone one's links find
  their refs gone, and so spend that name's revocations. Each answers `kept`: a gone repository
  revokes nothing.
- A recheck's `kept` comes from the listing of the repository's name now; tying each listing to
  the recorded ID would cost an API call a recheck. A repository renamed, with a new one under
  its old name that holds the same share's commit, keeps that share served after the renamed
  one deletes its ref, until the hourly check, which checks by ID. Pushing that commit takes
  read access to the renamed repository (Codex round 1 on #1280).

So a move is visible within seconds of the run, about the time of one fetch. A move taken some
other way, such as one an older server's opening left to its recheck, is taken at the hourly
check, which also revokes a link whose ref is gone. An error in one repository there leaves the
others' checked. The share the link left keeps working, at its own URL, until it is revoked.

**Revoked.** `zab share --revoke NAME` deletes the live ref and every `live.<NAME>.…` share on
GitHub, then asks the recheck above: the link, and the versions it led to, answer 404 at once.
A revoked token is recorded in `zab-revoked` and never taken again. By hand, on the host,
`shares` lists live links too, one line each, `<repo>  <name>  live  /<repo>/live/<token>/
/<repo>/<sha>/`; and `unshare <repo> <NAME>`, or the live link, or the token, revokes it with its
shares at once, a link recorded but not held yet (*A move cut short*) included, which `shares`
doesn't list and `all` takes too:

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files/src /opt/zab-files/venv/bin/python \
  /opt/zab-files/workshop/files/server.py unshare <repo> '<live link, token, or name>'
# share revoked repo=<repo>: revoked by hand      (once for the link, once for each share)
# revoked live link <name> of <repo>
# revoked live.<name>.<time> (<sha's first 12>) of <repo>
```

Like any share the server hasn't taken yet, the version of a recorded link whose move was cut
before its share was taken isn't revoked by `unshare`, which revokes only the link then: while
its ref is on GitHub, a request for its own URL takes it, and so may the hourly check through
another token of the link that names the same version, though never through the token revoked
(#1287; Codex round 4 on #1332). `unshare <repo> <NAME>` revokes every token of the name that
the store holds or has recorded, or that the mirror names, as the last fetch left it (#1386), by the
store's name where the store knows the link: one whose name the store has lost, as after a
rollback, is `?` in `shares` until the next move or hourly check, and its link, its token or
`all` revokes it (#1606), but until then only `all` revokes its versions with it: each that
`shares` still lists is revoked by its own link. That check gives only the link its name back: a
version that is itself `?` in `shares`, its name lost with `zab-share-names` (*Share links*,
above), stays open after it too when `unshare` revokes the live link: revoke it by its own link, or
with `all`. When git can't read the mirror, or the mirror is a
folder without its `HEAD`, as a stop while it was being made leaves one, it says so, revokes the
others, and exits 1. Then, while the repository is on GitHub, run `server.py purge <repo>`
(*Operations and bounds*), have the host fetch the repository again (step 3 of *Removing a
version for good*, below), and run `unshare` again. A token pushed since
that fetch isn't there to revoke, nor is one that only GitHub names because the mirror is gone:
`unshare` doesn't say so. Deleting the version's share refs on GitHub keeps any check whose fetch comes after it from
taking it. A check or request that fetched just before may still take it, from the mirror it
fetched, and a slow check does so more than a minute later (#1386).

**Removing a version for good,** as for a deletion request, while its repository is still on
GitHub. In this order (#1386):
1. **On GitHub, delete every ref at the version's commit,** which `git ls-remote` of the
   repository lists: each `refs/zab/shares/*` (a version pushed under a second name has two, and
   the host takes it through any; Codex round 4 on #1373), and each `refs/zab/turns/*`, which
   someone may have pushed there by hand, and which opens the version's URL as an answer's; and
   each `refs/zab/live/*`, a live link that still leads to the version, which then ends (to keep
   the link, have `zab share --live` run again first, which moves it to a new version).
2. **On the host, `sudo systemctl restart zab-files`** (participants' links answer 502 for a few
   seconds). It ends every check and request that fetched before step 1.
3. **Have the host fetch the repository, which drops those refs from its mirror:** open
   `https://<host>/<repo>/<40 hex digits of your own>/`, a commit nobody has, which answers `Not
   found`. Then, on the host, `sudo -u zab-files git -C /var/cache/zab-files/<repo>.git
   for-each-ref --points-at <the version's commit>` must print nothing. If it prints a ref, or the
   link answered `This link can't be opened yet`, that fetch is under way, failed or was put off:
   open such a link again after a minute.
4. **`shares <repo>`,** on the host, until no line of it names the version's commit. If a live
   link's line does (`<repo>  <name>  live  …`), the store still keeps that link, and the
   version's files with it. A link deleted in step 1: run `unshare <repo> '<the live link>'`,
   which revokes it and every version made for it. A link you keep: the hourly check moves it, so
   look again after that. If a share's line does, run `unshare <repo> '<its link>'`,
   which also records the commit, so that nothing takes it again.

The prune after step 4's `unshare` takes the version's files out of the store, unless it failed
or another share holds them: *By hand* (*Share links*, above) has the command that says whether
the commit is gone, `cat-file -e`, and the prune to run by hand. They are still on the host's
disk: the mirror has the version's objects too, which no URL reaches, until a gc of git's own drops them, at no set time, or
until `server.py purge <repo>`, run after step 3, removes the mirror: its line names what it couldn't
delete, and it exits 1 then (*Operations and bounds*). The next request that fetches makes the mirror again from GitHub, without them (#1599), but for a
file that another version, share or answer still on GitHub holds too, which comes back with it and
opens by that one's link: to be rid of the file, remove each of those.

The version's URL then answers `Not found`. That answer alone, without these steps, is a spot
check, since a read of the store that fails, a git that times out say, answers the same (Codex
round 3 on #1373). Once the repository is deleted, `unshare <repo> all` revokes every share and
live link the host still keeps of it.

**Upgrading to live links.** A host updated with *Updating a running server* (below) serves
them from its restart: the first fetch of each mirror after it takes `refs/zab/live/*`, and no
state changes form. Update the files host **before** rolling out the zab release with
`zab share --live` to the VMs: an older server answers its recheck 404, and the run fails,
saying so. A rollback is safe too: an older release ignores the live refs in the store
and the tokens in its files, and serves every share as before; the first record it writes drops
the tokens' names and IDs. After a later update, a link without its ID takes its current share's
as its own, never the ID of whatever repository has the name then, and the next move or hourly
check writes it again; a link whose share's ID is gone too doesn't move.

## SSH to the files host: open port 22, then close it

The host's security group admits only 80 and 443 (§1). Nothing else needs its port 22: the VMs
push their snapshots to GitHub, and the host fetches them from there. Open it for your own
address right before an SSH step, and close it when you are done: for the setup (§2, §3), the
update below, and anything else on the host, such as the waker in direct mode
(`workshop/waker/README.md`). The update repeats these blocks in its steps 0 and 8, where it runs
them; `tests/workshop/files/test_readme.py` keeps their commands the same as
here.

**Where from.** Your laptop, with the profile of the fleets' account (§1), never a machine
where coding agents run (BOOTSTRAP §13.2). **Never from a network you share with one,** such as
your home's if an agent machine is on it: the network reaches the internet from one address, so a
rule for it would admit that machine too (BOOTSTRAP §3.1). Open, and run every SSH step after it,
from another network: a phone's hotspot, a VPN, your office. The closing can run from anywhere. A
hotspot's address can change: if SSH stops connecting, open again.

**In one command** (#674): `workshop/adminserver/ssh-rule.sh --files-host`, from a reviewed
checkout, opens port 22 to this network's address alone, and `--files-host --close` closes it.
Each does what the blocks below do, finds the group the same way, and checks the read-back
itself. Opening also checks that the agent holds the dedicated key alone, and refuses the home
address, which it keeps in `~/.config/zab/homeip`. BOOTSTRAP §3.1 says how to record it
(`--record-home`, on that network) and how to save the dedicated key and the account's profile
(`--save-defaults`), and `--help` lists the options. The files host's profile and region, given
here, override the saved ones:

```bash
P=<aws-profile>; FR=<the files host's region>   # the fleets' account (§1)
~/zab-main/workshop/adminserver/ssh-rule.sh --files-host --profile "$P" --region "$FR"
```

It prints these lines. On the rules lines, the fields are separated by tabs; the last three, IPv6
ranges, source groups and prefix lists, are empty, so each such line ends with three tabs; and
the rules come in any order:

```text
home: not this network ($HOME/.config/zab/homeip)
address: <your address>/32 (checkip)
key: SHA256:…, alone in the agent
group: sg-…, the files host's group (profile <P>, region <FR>)
revoke sgr-…: True
authorize tcp 22 from <your address>/32: True
rules (protocol, ports, then IPv4 ranges, IPv6 ranges, groups and prefix lists):
  tcp	80	80	0.0.0.0/0			
  tcp	22	22	<your address>/32			
  tcp	443	443	0.0.0.0/0			
ok: 443 and 80 from 0.0.0.0/0, 22 from <your address>/32 alone
```

There is one `revoke` line for each old rule for port 22, and none when there is none. With
`--dry-run`, which changes nothing, it prints `DRY RUN: nothing changes` first, then the same
lines up to `group:`. Then come `would revoke sgr-…` and `would authorize tcp 22 from <your
address>/32`, and the rules as they are now. It ends `ok: the run would leave 443 and 80 from
0.0.0.0/0, 22 from <your address>/32 alone`. A `stopped: …` line says what to fix (BOOTSTRAP
§3.1).

Close, from any network:

```bash
~/zab-main/workshop/adminserver/ssh-rule.sh --files-host --close --profile "$P" --region "$FR"
```

```text
group: sg-…, the files host's group (profile <P>, region <FR>)
revoke sgr-…: True
rules (protocol, ports, then IPv4 ranges, IPv6 ranges, groups and prefix lists):
  tcp	80	80	0.0.0.0/0			
  tcp	443	443	0.0.0.0/0			
ok: 443 and 80 from 0.0.0.0/0
```

The blocks below are the same steps by hand, the fallback.

**That network's address, first:** `HOMEIP`, as in BOOTSTRAP §0. While still on that network, in
the terminal you will open from, record it: it is the agent machine's address too, and Open
refuses it, and refuses to run without it. If you share no network with an agent machine, or
have no such address at hand, set `HOMEIP=none` instead.

```bash
HOMEIP="$(curl -fsS https://checkip.amazonaws.com)/32"
echo "$HOMEIP"
# one address, /32
```

**Find the host's group,** in each new shell, before opening or closing. It finds the running
instance by its Name tag and its group through the instance, so that it never edits another
group of that name:

```bash
P=<aws-profile>; FR=<the files host's region>   # the fleets' account (§1)
FI=$(aws ec2 describe-instances --profile "$P" --region "$FR" \
  --filters Name=tag:Name,Values=zab-central-files Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
FSG=$(aws ec2 describe-instances --profile "$P" --region "$FR" --instance-ids "$FI" \
  --query 'Reservations[].Instances[].SecurityGroups[].GroupId' --output text)
[[ $FI =~ ^i-[0-9a-f]+$ && $FSG =~ ^sg-[0-9a-f]+$ ]] && echo ok || echo "stopped: instance '$FI', group '$FSG'"
# ok
```

`stopped` means not exactly one running instance with exactly one group: look before going on.

**Open.** It checks that checkip's answer is one address and not `HOMEIP`, and touches
nothing otherwise. Then it revokes every rule for port 22 alone (22 to 22), whatever its source:
an IPv4 or IPv6 range, a source group or a prefix list. Last, it admits your current address
alone. Each ingress call ends `--query Return --output text`, so it prints only `True`: by
default it would print the rule with the account ID.

```bash
FNEW="$(curl -fsS https://checkip.amazonaws.com)/32"
if ! [[ ${HOMEIP:-} == none || ${HOMEIP:-} =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  echo "stopped: set HOMEIP first (above)"
elif [[ $FNEW == "$HOMEIP" ]]; then
  echo "stopped: $FNEW is HOMEIP, an agent machine's address too: use another network"
elif [[ $FSG =~ ^sg-[0-9a-f]+$ && $FNEW =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  for R in $(aws ec2 describe-security-group-rules --profile "$P" --region "$FR" \
      --filters "Name=group-id,Values=$FSG" \
      --query 'SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId' --output text); do
    aws ec2 revoke-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
      --security-group-rule-ids "$R" --query Return --output text
  done
  aws ec2 authorize-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
    --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$FNEW,Description=admin}]" \
    --query Return --output text
else
  echo "stopped: group '$FSG', address '$FNEW'"
fi
# True (one more True before it for each old 22 rule it revoked)
```

**Close,** when you are done. It revokes every rule for port 22 alone, as Open does:

```bash
if [[ $FSG =~ ^sg-[0-9a-f]+$ ]]; then
  for R in $(aws ec2 describe-security-group-rules --profile "$P" --region "$FR" \
      --filters "Name=group-id,Values=$FSG" \
      --query 'SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId' --output text); do
    aws ec2 revoke-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
      --security-group-rule-ids "$R" --query Return --output text
  done
else
  echo "stopped: group '$FSG'"
fi
# True, once for each 22 rule
```

**Read the rules back** after each: one line per rule, with its protocol, ports, then its
sources: IPv4 ranges, IPv6 ranges, source groups and prefix lists.

```bash
aws ec2 describe-security-groups --profile "$P" --region "$FR" --group-ids "$FSG" \
  --query 'SecurityGroups[0].IpPermissions[].[IpProtocol,FromPort,ToPort,join(`","`,IpRanges[].CidrIp || `[]`),join(`","`,Ipv6Ranges[].CidrIpv6 || `[]`),join(`","`,UserIdGroupPairs[].GroupId || `[]`),join(`","`,PrefixListIds[].PrefixListId || `[]`)]' --output text
# opened: tcp 22 22 <your address>/32, then the 80 and 443 lines, in any order
# closed: the 80 and 443 lines only
```

When open, the 22 line names your `/32` alone, with its last three columns empty. Anything else
that reaches port 22 means someone changed the group. A second range or source on the 22 line
is gone after Close. `-1` (all traffic) or a port range around 22 is not: Open and Close revoke
only rules for port 22 alone, so that they never take one that also carries 80 or 443. Remove
such a rule by hand, and look, before you connect.

**Connect** as `ubuntu`, with your own key, and never forward your agent or X11:

```bash
ssh -o GlobalKnownHostsFile=/dev/null -o ForwardAgent=no -o ForwardX11=no ubuntu@<host>
```

Your `known_hosts` has the host's key from your earlier logins. Every login on this page has
`-o GlobalKnownHostsFile=/dev/null`: without it, ssh would take a key from your machine's
`/etc/ssh/ssh_known_hosts` too. If ssh asks you to confirm one, answer only after comparing its
`ED25519` fingerprint with the one those logins accepted
(`ssh-keygen -l -F <the host's address>`) or with the console's (§2).

## Updating a running server

**The route by hand,** for a host that runs a release before 0.2.18, and for break-glass. A host
updates from Zulip, with `!upgrade-files` (#993), once its bootstrap is done (*The in-band
update's bootstrap (once)*, below). On a host that runs zab 0.2.18 or later, that bootstrap
needs no update by hand before it, even when its release has no update helper (#1139). An older
host is updated here first: its server doesn't say which organization it serves, which the
helper's rollback checks, so the bootstrap refuses it.

**On a host bootstrapped already** (`systemctl is-enabled zab-files-update.timer` says
anything but `not-found`: `enabled`, or `disabled` once this paragraph's block has run, even
cut), this route is break-glass alone. In A, once step 1 has logged in and before anything
else, the helper is stopped (its run, every minute, would act on this route's staged server
and directories as on a cut install's), and root says whether it left a switch or a rollback
unfinished. One chain, which says `idle` and `none` only when each step before has worked:

```bash
sudo systemctl disable --now zab-files-update.timer &&
  until s=$(systemctl show -p ActiveState --value zab-files-update.service); [ "$s" = inactive ] || [ "$s" = failed ]; do sleep 5; done && echo idle &&
  sudo sh -c 'if test -e /var/lib/zab-files-update/switch-pending || test -e /var/lib/zab-files-update/rollback-pending; then echo pending; else echo none; fi'
# idle
# none
```

- `idle`, then `none`: for an update, go on with step 1; for a rollback alone, go straight on
  with *Rollback*'s chain, and not with step 1, whose last block removes `/opt/zab-files.old`,
  the release a rollback puts back. Step 8 turns the timer on again, in A, whichever way this
  route ends: step 7, a failed step 4 or 5, step 6 stopped before its renames, *Rollback*, a
  chain put right as *Rollback*'s last paragraph says, or a stop at step 1 (then that alone);
  not after step 7 or *Rollback* to a release without the helper, which step 8 and *Rollback*
  say. Until then the timer stays off, and each of step 8's own stops keeps it off.
- Anything else: stop, and change nothing. `pending` is a switch or a rollback the helper hasn't
  finished: step 1 would remove the `.old` it may need, and its recovery, once its timer runs
  again, would roll this route's release back, or, a rollback out of its tries, leave the host
  broken as it is. `sudo systemctl enable --now zab-files-update.timer`, and open an issue with
  what `ls -d /opt/zab-files*` and `sudo ls /var/lib/zab-files-update` print; unless `pending`
  is a `switch-pending` alone beside `/opt/zab-files` and `/opt/zab-files.new`, with no
  `/opt/zab-files.old`: a switch cut before its renames, or put back, that the helper's runs
  haven't finished (#1363). With the timer on again, its next run removes the marker once
  `zab-files` answers (a helper from before #1336, such as 0.2.25's, removes it without asking:
  step 1's `systemctl is-active zab-files caddy` then says whether it runs). Where the marker
  stays, that run's line says why (`sudo journalctl -u zab-files-update -n 30 --no-pager`):
  - a line about the service alone: **`broken`**'s *A line about the service alone* (below);
  - the disk's own error (`Read-only file system`, `No space left on device`), at the marker's
    removal or before it, at the helper's lock say: **`broken`**'s *Paste again first* and its
    bullet on a try's count (below);
  - anything else: the issue, as above.

  Then this chain again. No `idle` (systemctl's `Failed to …` instead): the timer may not be
  stopped; open an issue with that line. `idle` and neither word (sudo's own line instead):
  nothing was asked; find out why sudo fails.

For the deployer, who runs every step. It deploys a reviewed commit of `workshop/files`, with the zab
denylist it imports, to the files host, and never leaves it without a working service. It works
the same on a host installed with §1–§3 as on one updated before. In outline:
- **Steps 1–5 build and test the new release beside the running one,** which they don't touch:
  the code in `/opt/zab-files.new`, its own venv inside it, and a copy of the new unit, on port
  8081, that the selftest reaches through an SSH tunnel.
- **Step 6, the switch,** saves the running unit beside the running code, renames the code
  directories, installs the new unit and restarts the service once. Until that restart, the
  running process serves from what it loaded. The previous release stays as
  `/opt/zab-files.old`, with its unit.
- **The rollback,** at the end, puts the previous code and unit back in one block.

**When:** for a release that changes the files host's code, the paths that
`workshop/adminserver/files-host-paths` lists (#993). From the admin server's release that has
that list on, `!upgrade-server`'s plan says it, `files host: its code changes since <running>`
or `files host: unchanged since <running>`, against the admin server's running release, with
the release's `files_tree`; and each install's line in the admin server's
`/opt/zab-admin/deploys.jsonl` records its `files_tree`.

It takes about 30 minutes, with port 22 open throughout. The service is down only for its
restart, a second or two, while Caddy answers 502.

**The organization, from a release before #693.** Releases before #693 (zab 0.2.17 and
earlier) served `MathAgents` alone, built into the code. Since #693 there is no built-in
organization: the unit reads it from `/etc/zab-files/zab-files.env` (§3), which a host installed
or updated before has none of. Before the service restarts on such a release, that file must
exist, owned by `root:root` with mode `0644`, holding one line, `ZAB_FILES_ORG=<org>`:
`ZAB_FILES_ORG=MathAgents` for the MathAgents workshops' host. Without it the service exits at
its start with status 78 and stays down. Step 3 writes it, only where it is missing, from the
`FILES_ORG` that step 1 sets; the running release ignores it, and so does the rollback's. Steps 5
and 7 check that the new release serves it.

**Two terminals on the laptop,** both on a network no agent machine shares from step 0.6 on:
**A** holds the SSH session, **B** runs everything else (AWS, git, the selftest, curl). Each step says where it
runs. A command that may ask for something is alone in its block, so a paste never answers it:
git and ssh (a sign-in, a host key, your key's passphrase) and the selftest (its push).

### 0. Ready (B)

All of step 0 runs in **B**. On a network you share with an agent machine, start there: 0.1 to
0.5 run there, and 0.6 switches this machine to another network. Keep B open until step 8. It
keeps what step 0 sets: `FILES_HOST`, `FILES_ORG`, `REV`, `SCRATCH` and `URL` for the steps
after it, and `HOMEIP`, `P`, `FR` and `FSG` to open port 22 again (0.8) and to close it (step 8).

#### 0.1 The values

```bash
FILES_HOST=<host>
FILES_ORG=<org>
REV=<the reviewed commit to deploy>
SCRATCH=<a private repository in that organization, by its name alone>
URL='<a snapshot link to a Markdown or source file>'
```

- **`FILES_ORG`** is the GitHub organization the host serves (the top of this page), such as
  `MathAgents` for the MathAgents workshops' host.
- **`SCRATCH`** is the selftest's private scratch repository (§4), without `$FILES_ORG/`: the
  host's dedicated one, if it has one (the bootstrap's, below). For this update by hand, whose
  selftest you push yourself with your own key, your own participant repository, `<your slug>`,
  is a fine one too: the selftest only adds a ref
  under `refs/zab/turns/selftest/`. It creates no branch and changes no existing ref.
- **The snapshot link** is an answer's of one of your own bots, from the last 29 days, that links
  a Markdown or source file on your host, `https://<host>/…`. An older one answers 410 once the
  host runs #1595 (*An answer's link ends*; fewer days with a shorter `ZAB_FILES_SNAPSHOT_DAYS`,
  §3), which step 7 would take for a failure. Copy the link from Zulip. It is a capability: keep
  it in this terminal. **Without such an answer,** run §4's selftest first: it leaves a snapshot
  with a `README.md`, `https://<host>/<scratch>/<its commit>/README.md`, its commit the first
  field of the line that `git ls-remote "git@github.com:$FILES_ORG/<scratch>.git" '<the ref its
  last line names>'` prints. Run that alone: ssh may ask for your key's passphrase.

#### 0.2 The checkout

`~/zab` is BOOTSTRAP §1's clone, made here if this machine has none. Each of these two lines may
ask for your GitHub sign-in or your key's passphrase, so each is a block of its own: paste the
first, then the second.

```bash
ZAB_REPO=<the zab repository's clone URL>   # the one you deploy from, as in BOOTSTRAP §1
[ -d ~/zab ] || git clone "$ZAB_REPO" ~/zab
```

```bash
git -C ~/zab fetch origin
```

#### 0.3 The worktree

Only for a commit that is on `main`. The block checks `$REV` out in `~/zab-files-update`, and
makes that worktree first on a machine that has none:

```bash
if ! git -C ~/zab merge-base --is-ancestor "$REV" origin/main; then
  echo "stopped: $REV is not on origin/main"
elif [ -d ~/zab-files-update ]; then
  git -C ~/zab-files-update checkout --detach "$REV" &&
    git -C ~/zab-files-update log -1 --format='%h %s'
else
  git -C ~/zab worktree add --detach ~/zab-files-update "$REV" &&
    git -C ~/zab-files-update log -1 --format='%h %s'
fi
# git's own lines (HEAD is now at …), then, last, the commit and its subject
```

#### 0.4 Before anything changes

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "https://$FILES_HOST/_zab/static/files.css"
# 200
curl -sS -o /dev/null -w '%{http_code} %{content_type}\n' -H 'Sec-Fetch-Dest: document' "$URL"
# 200 text/html; charset=utf-8    (the rendered page)
```

#### 0.5 `HOMEIP`, while still on that network

The address of a network you share with an agent machine, which is that machine's address too.
0.8 refuses to open port 22 to it, and refuses to run without it. If you share no network with an
agent machine, or start away from it with no such address at hand, set `HOMEIP=none` instead.

```bash
HOMEIP="$(curl -fsS https://checkip.amazonaws.com)/32"
echo "$HOMEIP"
# one address, /32
```

#### 0.6 Another network

Switch this machine to a network no agent machine shares, such as a phone's hotspot. Both
terminals use it from here on, through step 8. Nothing to paste: 0.8 checks that the address it
opens is not `HOMEIP`.

#### 0.7 The host's group

It finds the running instance by its Name tag, and its group through the instance, so that it
never edits another group of that name:

```bash
P=<aws-profile>; FR=<the files host's region>   # the fleets' account (§1)
FI=$(aws ec2 describe-instances --profile "$P" --region "$FR" \
  --filters Name=tag:Name,Values=zab-central-files Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
FSG=$(aws ec2 describe-instances --profile "$P" --region "$FR" --instance-ids "$FI" \
  --query 'Reservations[].Instances[].SecurityGroups[].GroupId' --output text)
[[ $FI =~ ^i-[0-9a-f]+$ && $FSG =~ ^sg-[0-9a-f]+$ ]] && echo ok || echo "stopped: instance '$FI', group '$FSG'"
# ok
```

`stopped` means not exactly one running instance with exactly one group: look before going on.

#### 0.8 Open port 22, to this address alone

It checks that checkip's answer is one address and not `HOMEIP`, and touches nothing otherwise.
Then it revokes every rule for port 22 alone (22 to 22), whatever its source, and admits this
address alone:

```bash
FNEW="$(curl -fsS https://checkip.amazonaws.com)/32"
if ! [[ ${HOMEIP:-} == none || ${HOMEIP:-} =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  echo "stopped: set HOMEIP first (above)"
elif [[ $FNEW == "$HOMEIP" ]]; then
  echo "stopped: $FNEW is HOMEIP, an agent machine's address too: use another network"
elif [[ $FSG =~ ^sg-[0-9a-f]+$ && $FNEW =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]]; then
  for R in $(aws ec2 describe-security-group-rules --profile "$P" --region "$FR" \
      --filters "Name=group-id,Values=$FSG" \
      --query 'SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId' --output text); do
    aws ec2 revoke-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
      --security-group-rule-ids "$R" --query Return --output text
  done
  aws ec2 authorize-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
    --ip-permissions "IpProtocol=tcp,FromPort=22,ToPort=22,IpRanges=[{CidrIp=$FNEW,Description=admin}]" \
    --query Return --output text
else
  echo "stopped: group '$FSG', address '$FNEW'"
fi
# True (one more True before it for each old 22 rule it revoked)
```

`stopped: … is HOMEIP` means this machine is still on that network: do 0.6, then this block
again. If SSH stops connecting later, this network's address may have changed: this block and
0.9 again, in B.

#### 0.9 Read the rules back

One line per rule: its protocol, its ports, then its sources (IPv4 ranges, IPv6 ranges, source
groups, prefix lists):

```bash
aws ec2 describe-security-groups --profile "$P" --region "$FR" --group-ids "$FSG" \
  --query 'SecurityGroups[0].IpPermissions[].[IpProtocol,FromPort,ToPort,join(`","`,IpRanges[].CidrIp || `[]`),join(`","`,Ipv6Ranges[].CidrIpv6 || `[]`),join(`","`,UserIdGroupPairs[].GroupId || `[]`),join(`","`,PrefixListIds[].PrefixListId || `[]`)]' --output text
# tcp 22 22 <your address>/32, then the 80 and 443 lines, in any order
```

The 22 line names your `/32` alone, with its last three columns empty. Anything else that reaches
port 22, such as `-1` (all traffic) or a port range around 22, means someone changed the group.
0.8 and step 8 revoke only rules for port 22 alone, so that they never take one that also carries
80 or 443: remove such a rule by hand, and look, before you connect.

### 1. Log in, with the tunnel (A)

```bash
ssh -o GlobalKnownHostsFile=/dev/null -o ForwardAgent=no -o ForwardX11=no \
  -o ClearAllForwardings=no -o ExitOnForwardFailure=yes -L 8081:127.0.0.1:8081 ubuntu@<host>
```

`-L` forwards the laptop's port 8081 to step 5's staged server, as long as this session lasts.
If ssh says that port is in use on the laptop, use another one on the left
(`-L 8082:127.0.0.1:8081`) and in step 5's `--url` and `curl`. Until step 5, ssh may print
`connect failed: Connection refused` for it: harmless.

In that session, the host's name and organization for step 3 (0.1's), and the starting state:

```bash
cd /
FILES_HOST=<host>
FILES_ORG=<org>
lsb_release -ds; python3 --version
# Ubuntu 24.04.… LTS
# Python 3.12.…
systemctl is-active zab-files caddy
# active
# active
systemctl cat zab-files | grep -E '^# /|^ExecStart='
# # /etc/systemd/system/zab-files.service
# ExecStart=/opt/zab-files/venv/bin/python /opt/zab-files/workshop/files/server.py
ls -d /opt/zab-files*; ls -A /opt/zab-files
# /opt/zab-files, and /opt/zab-files.old after an earlier update
# src  venv  workshop, REVISION first after an earlier update, and FILES_TREE first, then
#   REVISION, on a host the update helper installed; and zab-files.service.installed last in
#   a tree a rollback put back (the helper's, *Rollback*'s, or a first install's .old)
systemctl is-active zab-files-staged
# inactive
ss -ltn | grep -c ':8081 '
# 0
sudo cat /etc/zab-files/zab-files.env
# ZAB_FILES_ORG=<org>, or, on a host that runs a release before #693:
# cat: /etc/zab-files/zab-files.env: No such file or directory
```

Where the output differs otherwise:
- **another organization than `$FILES_ORG`** in `zab-files.env`: the host serves that one. Stop,
  and find out which is right: an update never changes it (§3);
- **no `/opt/zab-files`:** an earlier switch or rollback stopped between its two renames, and
  `/opt/zab-files.old` holds the code that ran. Remove nothing: see the rollback's last
  paragraph first;
- **`zab-files-staged` not `inactive`:** a staged server left by an earlier attempt, perhaps
  from a `.new` that the next bullet removes. Run step 5's last block, which stops and removes
  it;
- **`/opt/zab-files.new` or `/opt/zab-files.failed`,** from an earlier attempt: the steps below
  need these names free, so `sudo rm -rf /opt/zab-files.new /opt/zab-files.failed`;
- **port 8081 in use,** with `zab-files-staged` inactive: log out, and take another port
  throughout (the `-L`, step 5's `sed` and `curl`);
- **anything else,** such as another Python (`requirements.txt` is pinned for 3.12) or a second
  `# /` line (a drop-in, which would apply to the new unit too): stop, and open an issue
  with what you found.

Last, `/opt/zab-files.old`, after an earlier update: the release before the running one, which
that update kept for a rollback (step 8). Step 6 needs the name free, so remove it; that ends the rollback to it. The
block removes it only while `/opt/zab-files` holds the running code, and changes nothing if
`.old` is already gone:

```bash
test -d /opt/zab-files/workshop && sudo rm -rf /opt/zab-files.old
ls -d /opt/zab-files*
# /opt/zab-files
```

### 2. `python3-venv` (A)

```bash
sudo apt-get update -q &&
  sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
  apt-get install -y -q --no-remove -o Dpkg::Options::=--force-confold \
  -o DPkg::Lock::Timeout=300 python3-venv
dpkg-query -W -f='${Status}\n' python3-venv
# install ok installed
```

`NEEDRESTART_MODE=l` makes needrestart list the services to restart, and restart none:
`zab-files` keeps running on what it loaded until step 6, even if apt upgrades `python3.12`
with it (`python3.12-venv` needs the same version). `--no-remove` makes apt stop, with nothing
installed, where the install would remove a package (`-y` alone would remove one that isn't
essential), and `--force-confold` keeps a configuration file changed on the host where a package
brings a new one, with no prompt (`DEBIAN_FRONTEND=noninteractive` doesn't cover dpkg's).
`apt-get update` stops at once while another apt holds the lists' lock (`Could not get lock
…/lists/lock`), and then the install doesn't run, on lists that may be old: run the block again
once that apt has ended. An update that only warns of a source out of reach (`W: Some index
files failed to download`) exits 0, and the install runs on the lists apt kept. The install
waits up to 300 s for dpkg's locks, which unattended-upgrades holds while it installs. It is the
bootstrap block's own command, as a test pins.

### 3. Stage the code (B, then A)

In **B**, only the committed files the service needs, as in §2, and the commit's ID. `mkdir`
fails if `/opt/zab-files.new` exists, and then nothing is extracted:

```bash
git -C ~/zab-files-update archive HEAD src/zab/__init__.py src/zab/admin/__init__.py \
    src/zab/admin/tagcheck.py src/zab/workspace/__init__.py src/zab/workspace/denylist.py \
    workshop/adminserver/files-host workshop/adminserver/github-known-hosts workshop/files |
  ssh -o GlobalKnownHostsFile=/dev/null -o ForwardAgent=no -o ForwardX11=no ubuntu@"$FILES_HOST" \
    "sudo mkdir -m 0755 /opt/zab-files.new && sudo tar -x -C /opt/zab-files.new &&
     echo $(git -C ~/zab-files-update rev-parse HEAD) | sudo tee /opt/zab-files.new/REVISION"
# the commit's full ID
```

In **A**:

```bash
sudo chmod 0755 /opt/zab-files.new/workshop/files/askpass.py
ls -A /opt/zab-files.new
# REVISION  src  workshop
sed "s/^files\.mathagents\.org {/$FILES_HOST {/" /opt/zab-files.new/workshop/files/Caddyfile |
  diff /etc/caddy/Caddyfile - && echo same Caddyfile
# same Caddyfile
```

The `sed` puts your host in the shipped Caddyfile's place, as §2 did. If the Caddyfiles differ
otherwise, go on: the server runs behind either. Nothing here restarts Caddy: install the new one
after the update ("Operations and bounds").

Then the organization the new release serves (*The organization, from a release before #693*,
above), still in **A**. The block writes `zab-files.env` from step 1's `FILES_ORG` only where it
is missing, as `root:root`, mode `0644`, and never changes one that is there. It writes nothing
unless `FILES_ORG` has the form of a GitHub organization's name, as the server checks it:
letters, digits and inner hyphens, at most 39 characters:

```bash
if [[ $FILES_ORG =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]]; then
  sudo test -f /etc/zab-files/zab-files.env ||
    { sudo install -m 0644 -o root -g root /dev/null /etc/zab-files/zab-files.env &&
      printf 'ZAB_FILES_ORG=%s\n' "$FILES_ORG" | sudo tee /etc/zab-files/zab-files.env >/dev/null; }
  sudo stat -c '%a %U:%G' /etc/zab-files/zab-files.env
  sudo cat /etc/zab-files/zab-files.env
else
  echo "stopped: FILES_ORG='$FILES_ORG' is no GitHub organization's name"
fi
# 644 root:root
# ZAB_FILES_ORG=<org>
```

`stopped: FILES_ORG='…'` means this shell's `FILES_ORG` is empty or misspelt, and nothing was
written: set it as in step 1, then run the block again. Another mode or owner, on a file written
before, still works, since systemd reads the file as root. To match, run
`sudo chown root:root /etc/zab-files/zab-files.env`, then
`sudo chmod 0644 /etc/zab-files/zab-files.env`.

### 4. The venv, and its imports (A)

```bash
sudo python3 -m venv /opt/zab-files.new/venv
sudo /opt/zab-files.new/venv/bin/python -m pip install -q --disable-pip-version-check \
  --root-user-action=ignore --require-hashes --no-deps --only-binary :all: \
  -r /opt/zab-files.new/workshop/files/requirements.txt
/opt/zab-files.new/venv/bin/python -m pip list --disable-pip-version-check
# linkify-it-py 2.2.0, markdown-it-py 4.2.0, mdit-py-plugins 0.6.1, mdurl 0.1.2, pip 24.0,
# Pygments 2.21.0: one a line, under a header
```

- `ensurepip is not available` means step 2 didn't install `python3-venv`: run
  `sudo rm -rf /opt/zab-files.new/venv`, then steps 2 and 4 again.
- A hash mismatch, or no matching distribution: stop, and open an issue. pip installs
  exactly the pinned wheels, and `--only-binary :all:` never builds a package as root.

Then the imports, as the service's user, with its unit's `PYTHONPATH`. Loading `server.py`
loads `render.py` and warms it up, as the service does:

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files.new/src /opt/zab-files.new/venv/bin/python - <<'CHECK'
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("staged", "/opt/zab-files.new/workshop/files/server.py")
server = sys.modules["staged"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
page = server.RENDER and server.RENDER.render("a.md", b"$x^2$\n", base="/r/0")
print(sys.prefix, "rendering on" if page and b'class="math inline"' in page else "RENDERING OFF")
CHECK
# /opt/zab-files.new/venv rendering on
```

`RENDERING OFF`, after a line `rendering off: <error>`, means the venv lacks a library: stop.

### 5. The staged server, and the selftest through the tunnel (A, B, then A)

In **A**, the new unit as `zab-files-staged`: it runs the staged directory, on port 8081, with a
cache and a share store of its own, under the new unit's sandbox and credential, and its first gone check
(*Operations and bounds*) 10 seconds after a start rather than 5 minutes. It goes in `/run/systemd/system`,
which a reboot clears, and it is never enabled:

```bash
sed -e 's#/opt/zab-files/#/opt/zab-files.new/#g' \
    -e 's#/server\.py$#/server.py --port 8081 --cache /var/cache/zab-files-staged --shares /var/lib/zab-files-staged/shares --check-delay 10#' \
    -e 's#^CacheDirectory=zab-files$#CacheDirectory=zab-files-staged#' \
    -e 's#^StateDirectory=zab-files$#StateDirectory=zab-files-staged#' \
    /opt/zab-files.new/workshop/adminserver/files-host/zab-files.service |
  sudo tee /run/systemd/system/zab-files-staged.service >/dev/null
diff /opt/zab-files.new/workshop/adminserver/files-host/zab-files.service /run/systemd/system/zab-files-staged.service
# 9,10c9,10
# < ExecStart=/opt/zab-files/venv/bin/python /opt/zab-files/workshop/files/server.py
# < Environment=PYTHONPATH=/opt/zab-files/src
# ---
# > ExecStart=/opt/zab-files.new/venv/bin/python /opt/zab-files.new/workshop/files/server.py --port 8081 --cache /var/cache/zab-files-staged --shares /var/lib/zab-files-staged/shares --check-delay 10
# > Environment=PYTHONPATH=/opt/zab-files.new/src
# 12c12
# < CacheDirectory=zab-files
# ---
# > CacheDirectory=zab-files-staged
# 15c15
# < StateDirectory=zab-files
# ---
# > StateDirectory=zab-files-staged
sudo systemctl daemon-reload
sudo systemctl restart zab-files-staged
sleep 5; systemctl is-active zab-files-staged
# active
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8081/_zab/static/files.css
# 200
sudo journalctl -u zab-files-staged --since '2 min ago' --no-pager -o cat | grep -e serving -e organization
# serving the repositories of <org>
```

If it isn't `active`, `sudo journalctl -u zab-files-staged --no-pager -n 30` says why. The last
line must name `$FILES_ORG`.
- **`no GitHub organization: …`** or **`not a GitHub organization: '…'`**: `zab-files.env` is
  missing, or names no organization. Fix it, then start the staged server again. The running
  service isn't affected, since it read the file, if at all, when it started.
  1. Remove the file: `sudo rm -f /etc/zab-files/zab-files.env`.
  2. Set `FILES_ORG` as in step 1.
  3. Run step 3's last block again. It must print `644 root:root`, then `ZAB_FILES_ORG=<org>`.
  4. Run `sudo systemctl restart zab-files-staged`.
  5. Repeat this block's last three commands, from `sleep 5`.
- **`serving the repositories of …` names another organization than `$FILES_ORG`:** stop, as
  for step 1's `zab-files.env`.

In **B**, the selftest through the tunnel. It pushes to `$SCRATCH` over SSH, with your GitHub
key, and is alone in its block, since ssh may ask for that key's passphrase:

```bash
cd ~/zab-files-update &&
  ./workshop/files/selftest.sh "$SCRATCH" --org "$FILES_ORG" --url http://127.0.0.1:8081 --push-url "git@github.com:$FILES_ORG/$SCRATCH.git"
# PASS: snapshot file served; branch SHA, tracked auth.json and traversal return 404
# PASS: 9 files rendered (Markdown with math, 8 languages); ?raw=1 exact
# Retained synthetic test ref: refs/zab/turns/selftest/… in <org>/<scratch>
```

- **Your key's passphrase.** If B runs BOOTSTRAP §2.1's agent, which holds `zab-deployer` alone, ssh
  offers that key first. It is not on your GitHub account, so ssh goes on to your usual GitHub
  key, which may ask for its passphrase.
- **`ERROR: Repository not found.`** GitHub refused the push: the key ssh used can't see this
  private repository, or `$SCRATCH` names none (`echo "$SCRATCH"`). GitHub answers both alike.
  Without `--push-url`, the push goes over HTTPS with whatever credentials git has stored for
  it, perhaps another account's, and can fail the same way (`remote: Repository not found.`)
  where this SSH form passes.
- **`anonymous repository visibility check failed (HTTP 403)`** is GitHub's anonymous rate limit,
  which a phone's shared address can reach: try again later.

Then the known snapshot, through the staged server. Its first request fetches that whole
repository with the read-only token: if it prints nothing, try again after a minute. If it
fails again, `sudo journalctl -u zab-files-staged` in A says why. A large repository, whose fetch
goes on for minutes with nothing in the journal (*Operations and bounds*), or is cut off (`fetch
failed`), doesn't stop the update: the selftest covered the rest, and step 7 checks this link on the
running service, whose mirror of it exists.

```bash
curl -sS -H 'Sec-Fetch-Dest: document' "http://127.0.0.1:8081/${URL#https://$FILES_HOST/}" |
  grep -o '<main class="[a-z]*"'
# <main class="markdown"    (or "source", for a source file)
```

**The gone check, with the production token** (#714), in **A**: a copy of one of the staged
server's mirrors under a name that no repository has, which its first check after a restart
must remove. It touches only the staged cache, `/var/cache/zab-files-staged`:

```bash
M=$(sudo ls /var/cache/zab-files-staged | grep -m1 -E '^[a-z0-9._-]+\.git$'); echo "$M"
# one of its mirrors: <your scratch repository>.git, or the link's
PROBE="zab-gone-probe-$(date +%s)"
sudo cp -a "/var/cache/zab-files-staged/$M" "/var/cache/zab-files-staged/$PROBE.git"
sudo systemctl restart zab-files-staged
sleep 60; sudo journalctl -u zab-files-staged --since '2 min ago' --no-pager -o cat |
  grep -e 'mirror removed' -e 'gone check'
# mirror removed repo=zab-gone-probe-…: deleted or transferred
# gone check: <n> mirrors, <n> exist, 1 not found, 0 unknown; removed zab-gone-probe-…
sudo ls /var/cache/zab-files-staged | grep -c zab-gone-probe
# 0
```

Anything else is a failure of step 5: `unknown` above 0, `the token reads no other private
repository`, or no `mirror removed` line. The production token can't read what the check needs:
check its repository access and expiry (§3) before going on.

**A share, end to end** (#710), through the tunnel: a parentless commit holding one file,
pushed to `refs/zab/shares/probe-<time>` of `$SCRATCH`, as `zab share` pushes one; opened, its
root listed, its ref deleted, the recheck, and then the 404. In **B**, the commit and its names:

```bash
PD=$(mktemp -d) && git -C "$PD" init -q && printf 'probe\n' > "$PD/probe.txt" &&
  git -C "$PD" add probe.txt &&
  git -C "$PD" -c user.name=probe -c user.email=probe@example.invalid commit -q \
    -m "zab share probe" -m "Path: probe.txt" -m "Nonce: $(openssl rand -hex 32)" &&
  PROBE_SHA=$(git -C "$PD" rev-parse HEAD) && PROBE_REF="refs/zab/shares/probe-$(date +%s)" &&
  echo "$PROBE_REF $PROBE_SHA"
# refs/zab/shares/probe-<time> <its commit>
```

The push, alone, since ssh may ask for your GitHub key's passphrase:

```bash
git -C "$PD" push -q "git@github.com:$FILES_ORG/$SCRATCH.git" "HEAD:$PROBE_REF"
```

Then, still in **B**, the file and the share's root:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/$PROBE_SHA/probe.txt"
# 200    (a 404 or 503 in the first seconds: the fetch's cooldown; try again after 10 seconds)
curl -sS "http://127.0.0.1:8081/$SCRATCH/$PROBE_SHA/" | grep -o 'href="[^"]*"'
# href="/<scratch>/<its commit>/probe.txt"    (that line alone)
```

In **A**, the deployer's listing of the staged store:

```bash
sudo -u zab-files env PYTHONPATH=/opt/zab-files.new/src /opt/zab-files.new/venv/bin/python \
  /opt/zab-files.new/workshop/files/server.py --cache /var/cache/zab-files-staged \
  --shares /var/lib/zab-files-staged/shares shares
# <scratch>  probe-<time>  <date>  /<scratch>/<its commit>/  probe.txt
```

In **B**, the ref deleted, alone (the passphrase again):

```bash
git -C "$PD" push -q "git@github.com:$FILES_ORG/$SCRATCH.git" ":$PROBE_REF"
```

Then the recheck, the 404, and the scratch commit gone:

```bash
curl -sS -X POST "http://127.0.0.1:8081/_zab/recheck/$SCRATCH/$PROBE_SHA"
# revoked
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/$PROBE_SHA/probe.txt"
# 404
rm -rf "$PD"
```

In **A**, the listing again prints nothing (the block above, again). A recheck that answers
`Busy; retry shortly` is GitHub not answering the token: wait a minute, then the recheck again
(each share once every 10 seconds). Anything else is a failure of step 5: stop, as above.

**A live link, end to end** (#1109), through the tunnel: a share as above, with a live ref at
it, as `zab share --live` pushes them; the share opened, the recheck, the redirect, then both
refs deleted, the recheck, and the 404. In **B**, the commit, its names and a token:

```bash
PD=$(mktemp -d) && git -C "$PD" init -q && printf 'live probe\n' > "$PD/probe.txt" &&
  git -C "$PD" add probe.txt &&
  git -C "$PD" -c user.name=probe -c user.email=probe@example.invalid commit -q \
    -m "zab share probe" -m "Live: probe" -m "Path: probe.txt" -m "Nonce: $(openssl rand -hex 32)" &&
  PROBE_SHA=$(git -C "$PD" rev-parse HEAD) && LIVE_TOKEN=$(openssl rand -hex 16) &&
  PROBE_REF="refs/zab/shares/live.probe.$(date +%s)" && LIVE_REF="refs/zab/live/probe/$LIVE_TOKEN" &&
  echo "$PROBE_REF $LIVE_REF $PROBE_SHA"
# refs/zab/shares/live.probe.<time> refs/zab/live/probe/<token> <its commit>
```

The push of both refs, alone (the passphrase):

```bash
git -C "$PD" push -q "git@github.com:$FILES_ORG/$SCRATCH.git" "HEAD:$PROBE_REF" "HEAD:$LIVE_REF"
```

Then, in **B**, the share opened, the recheck, and the redirect:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/$PROBE_SHA/probe.txt"
# 200    (a 404 or 503 in the first seconds: try again after 10 seconds)
curl -sS -X POST "http://127.0.0.1:8081/_zab/recheck/$SCRATCH/live/$LIVE_TOKEN"
# live
curl -sS -o /dev/null -D - "http://127.0.0.1:8081/$SCRATCH/live/$LIVE_TOKEN/probe.txt" |
  grep -i -e '^HTTP' -e '^location' -e '^cache-control'
# HTTP/1.0 302 Found
# Location: /<scratch>/<its commit>/probe.txt
# Cache-Control: no-store
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/live/$(openssl rand -hex 16)/probe.txt"
# 404
```

In **A**, the staged store's listing (the block above, again) shows the share and, last, the
line `<scratch>  probe  live  /<scratch>/live/<token>/  /<scratch>/<its commit>/`. In **B**,
both refs deleted, alone (the passphrase again):

```bash
git -C "$PD" push -q "git@github.com:$FILES_ORG/$SCRATCH.git" ":$PROBE_REF" ":$LIVE_REF"
```

Then the recheck, the 404s, and the scratch commit gone:

```bash
curl -sS -X POST "http://127.0.0.1:8081/_zab/recheck/$SCRATCH/live/$LIVE_TOKEN"
# revoked
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/live/$LIVE_TOKEN/probe.txt"
# 404
curl -sS -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:8081/$SCRATCH/$PROBE_SHA/probe.txt"
# 404
rm -rf "$PD"
```

The listing in **A** prints nothing again. `Busy; retry shortly` from a recheck: wait 10
seconds and run it again. Anything else is a failure of step 5: stop, as above.

Back in **A**, stop and remove the staged server, whatever the results:

```bash
sudo systemctl stop zab-files-staged
sudo rm /run/systemd/system/zab-files-staged.service
sudo systemctl daemon-reload
sudo rm -rf /var/cache/zab-files-staged /var/lib/zab-files-staged
```

**If step 4 or 5 failed,** stop here: `sudo rm -rf /opt/zab-files.new` in A, then step 8 from
its start (in A on a host bootstrapped already, then its two blocks in B, which close port
22), and open an issue with what failed. The running service was
never touched.

### 6. The switch (A)

One chain: if a command fails, the rest doesn't run, and it prints `stopped`. It checks that
step 5 is cleaned up, saves the running unit as `zab-files.service.installed` in the running
code's directory, renames that directory to `/opt/zab-files.old` and the staged one to
`/opt/zab-files`, installs the new unit, and restarts the service:

```bash
test ! -e /opt/zab-files.old && test ! -e /run/systemd/system/zab-files-staged.service &&
  test -x /opt/zab-files.new/venv/bin/python &&
  sudo cp /etc/systemd/system/zab-files.service /opt/zab-files/zab-files.service.installed &&
  sudo mv -T /opt/zab-files /opt/zab-files.old &&
  sudo mv -T /opt/zab-files.new /opt/zab-files &&
  sudo install -m 0644 /opt/zab-files/workshop/adminserver/files-host/zab-files.service /etc/systemd/system/zab-files.service &&
  sudo systemctl daemon-reload &&
  sudo systemctl restart zab-files &&
  sleep 5 && systemctl is-active zab-files ||
  echo "stopped: ls -d /opt/zab-files* tells where (below)"
# active
```

Anything else: `ls -d /opt/zab-files*`. With both `/opt/zab-files` and `/opt/zab-files.new`
there, the chain stopped before the renames, and the service runs as before: read the error
above `stopped`, if any (a failed `test` prints none: something from step 1 or 5 is left),
then step 5's last block, `.new` removed, then step 8 from its start.
Without `/opt/zab-files`, see the rollback's last paragraph. Otherwise, roll back (below).

The venv works under its new path: Python finds it from the interpreter's path. Its own scripts,
such as `venv/bin/pip`, still name `/opt/zab-files.new` and no longer run. Nothing uses them; run
`venv/bin/python -m pip` instead.

### 7. Check (A, then B)

In **A**:

```bash
grep '^ExecStart=' /etc/systemd/system/zab-files.service; cat /opt/zab-files/REVISION
# ExecStart=/opt/zab-files/venv/bin/python /opt/zab-files/workshop/files/server.py
# the full ID of $REV
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/_zab/static/files.css
# 200
sudo journalctl -u zab-files --since '10 min ago' --no-pager -o cat | grep -c -e 'rendering off' -e Traceback
# 0
sudo journalctl -u zab-files --since '10 min ago' --no-pager -o cat | grep -e serving -e organization
# serving the repositories of <org>
```

In **B**:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "https://$FILES_HOST/_zab/static/files.css"
# 200
curl -sS -H 'Sec-Fetch-Dest: document' "$URL" | grep -o '<main class="[a-z]*"'
# <main class="markdown"    (or "source")
curl -sS -o /dev/null -w '%{http_code} %{content_type}\n' "$URL?raw=1"
# 200 text/plain; charset=utf-8
```

Back in **A**, the running service's first gone check (#714), 5 minutes after its restart: one
line, with nothing removed unless a repository was deleted.

```bash
sudo ls -ld /var/lib/zab-files
# drwx------ … zab-files zab-files … /var/lib/zab-files    (the share store's state, #710)
sleep 330; sudo journalctl -u zab-files --since '10 min ago' --no-pager -o cat |
  grep -e 'gone check' -e 'share check'
# gone check: <n> mirrors, <n> exist, 0 not found, 0 unknown; removed none
# share check: <n> repositories with shares; revoked 0
```

- **`unknown` above 0:** GitHub didn't answer for those repositories, or refused the token (an
  expiry, a revoked approval, an outage). Nothing was removed.
- **`the token reads no other private repository: none removed, kept …`:** the token lists no
  private repository of the organization it reads: its access, or its approval, is gone.
- **`… gone at once: none removed, kept …`:** more than 3 repositories, or a quarter, not found at
  once; the line names them.
- **`not found` above 0, with `removed …`:** those repositories are gone on GitHub, and their
  mirrors with them.
- **`; not checked, record unreadable: <repos>`,** at the end of the share check's line: the links
  of those repositories answer 503 (#1606). *The record* (*Share links*) says how to put each right.
  `every repository (their directory: <why>)` is the stores' own directory, which can't be listed,
  and `<repo> (zab-share-ids: <why>)` a repository whose links still open, but of which the check
  revokes none, or, at `a share without its ID`, every one but such a share: *Another part of a
  store that can't be read*, there too.

For each of the first three, stop and check the token's repository access (§3: all
repositories, Contents read-only) before purging anything; then purge by hand those the line
names that are deleted on GitHub (*Operations and bounds*). The update itself stands.

Then, in **B**, the selftest against your host, alone, since ssh may ask for your GitHub key's
passphrase. It pushes over SSH, as in step 5, whose notes on the passphrase and on
`Repository not found` hold here too:

```bash
cd ~/zab-files-update &&
  ./workshop/files/selftest.sh "$SCRATCH" --org "$FILES_ORG" --url "https://$FILES_HOST" --push-url "git@github.com:$FILES_ORG/$SCRATCH.git"
# the same three lines as in step 5
```

Last, open `$URL?view` in a browser: the page renders, with its math typeset. Without `?view`, a
browser that opened the link before keeps its cached raw text (*Rendered views*, Caching).

If a check fails, roll back.

### 8. Close port 22 (B)

**First, on a host bootstrapped already** (this section's paragraph *On a host bootstrapped
already*), in A. After step 7, as after *Rollback*, root says first whether the release that
runs now has the helper, by *Rollback*'s question (*After a first install*): at `no helper`,
its `no helper` path, and none of the blocks below in A, since a release without the helper
can't say what runs. **After a change by hand alone** (step 7, *Rollback*), the helper's status
moved aside, once no request is served. The helper writes its status only when a run
reports, so after a change by hand it would go on naming what the helper last installed:
`!version` would show that, and `!upgrade-files` compare with it; after a rollback by hand,
`!upgrade-files` of the release rolled back would find nothing to change. With none, the
helper's next run, in its own unit, writes `ready` with what runs now: the release, and its
commit and `files_tree` as the tree records them. A tree updated by hand has no `FILES_TREE`,
so `!version` says `· unknown` until the next in-band update; a release put back keeps its
own. But a run that finds a request served, a replayed one that a killed apply left, ends
before it says `ready`, and the status would stay missing. A replay needs a request the helper
took before, so root says first whether it ever took one (`taken.jsonl`), as *After an update
by hand* asks (#1164). Where it took none, the status is moved at any answer of the request's
URL, from `update.toml`, but a `2xx`: with no request read, the helper's next run writes
`ready` all the same, while any `2xx` is a body it takes for a request. Where it took one,
only at `404`, none served; at any other answer, nothing is moved, and the timer stays off.
At `200`, a request served, nothing is moved either way. After
a route that changed nothing (a stop at step 1, a failed step 4 or 5, a switch's cut undone),
the status stays as it is: a `broken` one is what has the helper's next run check the service.

```bash
LEDGER=$(sudo sh -c 'if test -s /var/lib/zab-files-update/taken.jsonl; then echo "requests taken"; else echo "none taken"; fi') &&
  U=$(sudo sed -n 's/^request = "\(.*\)"$/\1/p' /etc/zab-files/update.toml) && [ -n "$U" ] &&
  { A=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 30 "$U") || [[ $A == 2[0-9][0-9] ]] || A=000; } &&
  case "$LEDGER:$A" in
    *:200) echo "stopped: a request is served at $U" ;;
    *:404 | "none taken":[!2]*) sudo sh -c 'test ! -e /var/lib/zab-files-update/status/status.json || mv -f /var/lib/zab-files-update/status/status.json /var/lib/zab-files-update/status/status.json.before-hand' && echo "moved aside" ;;
    *) echo "stopped: $U answered $A, neither a request nor none (000: no answer)" ;;
  esac
# moved aside
```

- `moved aside`: go on.
- `stopped: a request is served at …`: nothing was moved; **not** the timer's block below,
  which stays off. The request says whose it is: `curl -s --noproxy '*' <that URL>` prints
  it, with its `expires` and `nonce`. Note both. `expires` not past: an apply at work, which
  withdraws it at its end, within 20 minutes; or one that was killed after it published the
  request (a `kill -9` withdraws nothing), which stays served. Either way, wait until
  `expires`, at most 25 minutes after the request was published, then run this block again
  until it says `moved aside`. A request still served then is the one a killed apply left
  only where `curl` prints the nonce you noted; another nonce is a new apply's, at work
  (Codex on #1297): note its own, and wait for its `expires` in turn. Past, with the nonce you
  noted: one an apply that was killed left, which nothing but the next apply withdraws.
  Withdraw it on the admin server as an apply withdraws its own: by the nonce you noted, whose
  `expires` is past, under the request directory's lock, as `zab-admin`, whose the directory
  is (ADMIN §1.3), so that a request an apply has put there since is kept:

  ```bash
  sudo -u zab-admin flock /var/lib/zab-files-request/.lock /usr/bin/python3 -I -c 'import json, os, sys; p = "/var/lib/zab-files-request/request.json"; os.path.exists(p) or sys.exit("none served: withdrawn already"); f = json.load(open(p)); f.get("nonce") == sys.argv[1] or sys.exit("another request, kept"); os.unlink(p); print("withdrawn")' <the nonce you noted>
  # withdrawn
  ```

  `none served: withdrawn already`: an apply has withdrawn it since. Then this block again, on
  the files host, until it says `moved aside`. `another request, kept`: the one served now is a
  new apply's, and nothing was withdrawn: note its nonce, and wait for its `expires` as above.
- `stopped: … answered …, neither a request nor none`: on a host whose helper took requests
  before, or at a `2xx` other than `200`, nothing was moved, and the timer stays off: the
  helper couldn't tell either. Find out why the admin server answers so (its Caddy, the
  network), then this block again.
- No line of the block's: nothing was moved (root couldn't say whether the helper took a
  request, `update.toml` couldn't be read or has no `request` line, or sudo failed: the line
  above says which, or there is no line at all). The timer stays off: open an issue with that
  line, or with what `sudo grep -c '^request = ' /etc/zab-files/update.toml` says.

**Then, whichever way this route ends** (step 7, a failed step 4 or 5, step 6 stopped before
its renames, *Rollback*, a chain put right as *Rollback*'s last paragraph says, a stop at step
1; but not after step 7 or a rollback to a release without the helper, which this step's first
paragraph and *Rollback* say, nor while the block above says no `moved aside` after a change
by hand), the
staged server's two directories made again where step 5 removed them, which the helper's next
update needs before it starts (a directory made after it started is read-only to it), and its
timer on again. Until this block runs, the timer is off: each stop of step 8's before it keeps
it off; a block cut before `active` leaves it unknown (below).

```bash
sudo systemd-tmpfiles --create /etc/tmpfiles.d/zab-files-update.conf &&
  sudo systemctl enable --now zab-files-update.timer &&
  systemctl is-active zab-files-update.timer
# active
```

No `active` (a lost connection, say): the timer may be on or off. Before any further change by
hand, the chain of *On a host bootstrapped already* again; at the route's end, this block again.

**After `moved aside` alone,** the status the helper's run writes, within three minutes:

```bash
for i in $(seq 36); do sudo test -e /var/lib/zab-files-update/status/status.json && break; sleep 5; done
sudo cat /var/lib/zab-files-update/status/status.json
# {"version": 1, "running": {"release": "v…", "commit": "…", "files_tree": "…"}, "plan": "", "phase": "ready", "updated": "…"}
```

Its `running` names the release that runs now: step 7's, or the one *Rollback* put back. No
such line (`No such file or directory`), or another release: the helper hasn't said what runs.
Open an issue with what `sudo journalctl -u zab-files-update -n 30 --no-pager` says, before
you close port 22.

In **B**, which still holds `P`, `FR` and `FSG` from step 0.7. Close revokes every rule for port 22
alone, as 0.8 does:

```bash
if [[ $FSG =~ ^sg-[0-9a-f]+$ ]]; then
  for R in $(aws ec2 describe-security-group-rules --profile "$P" --region "$FR" \
      --filters "Name=group-id,Values=$FSG" \
      --query 'SecurityGroupRules[?!IsEgress && FromPort==`22` && ToPort==`22`].SecurityGroupRuleId' --output text); do
    aws ec2 revoke-security-group-ingress --profile "$P" --region "$FR" --group-id "$FSG" \
      --security-group-rule-ids "$R" --query Return --output text
  done
else
  echo "stopped: group '$FSG'"
fi
# True, once for each 22 rule
```

`stopped: group ''` means this shell has no `FSG`, such as a new terminal: run step 0.7's block,
then this one again.

Then read the rules back, as in 0.9:

```bash
aws ec2 describe-security-groups --profile "$P" --region "$FR" --group-ids "$FSG" \
  --query 'SecurityGroups[0].IpPermissions[].[IpProtocol,FromPort,ToPort,join(`","`,IpRanges[].CidrIp || `[]`),join(`","`,Ipv6Ranges[].CidrIpv6 || `[]`),join(`","`,UserIdGroupPairs[].GroupId || `[]`),join(`","`,PrefixListIds[].PrefixListId || `[]`)]' --output text
# the 80 and 443 lines only
```

Any other line is a rule that still admits something: Close revokes only rules for port 22
alone, never `-1` (all traffic) or a port range around 22. Remove such a rule by hand, and open
an issue.

Then, for a deployment with the end-to-end rig (a test VM, the test users and bots: SPEC §15.3),
run its scenario 9 against the host from a checkout of the deployed commit:
`ZAB_E2E_FILES_URL=https://<host> uv run --with boto3 python tests/e2e/run.py --scenarios 9` (it
sets `ZAB_LIVE=e2e`; without `ZAB_E2E_FILES_URL`, it checks `https://files.mathagents.org`). The
rig's repository, `ZAB_E2E_REPO`, is one of `<org>`'s: `MathAgents/zab-test` without it.

Keep `/opt/zab-files.old` until the next update: the rollback needs it.

### Rollback (A, then B)

When step 6 or 7 fails, or later, while `/opt/zab-files.old` exists. Port 22 is still open after
a failed step 6 or 7. Later, start in a new B: 0.1's `FILES_HOST=` and `URL=` lines (B's check
below uses them), step 0.5 on the network you share with an agent machine, then 0.6 to 0.9;
then log in, in A, as step 1 begins, and on a host bootstrapped already, the chain of *On a
host bootstrapped already* (above), which must say `idle` and `none`. Not the rest of step 1:
its last block removes `/opt/zab-files.old`, which is what this puts back. In **A**, one chain
puts the previous code and its unit back, and restarts; it prints `stopped` if a command fails.
Weeks after the update, 0.1's snapshot link may have ended, and answers 410 where B's check
expects 200: give `URL=` a link from the last 29 days, as 0.1 says (#1599). Before a rollback to a
release without #1743, run the `find` of *Another part of a store that can't be read* (*Share
links*, above): while it prints a path, that release's next prune in that store can delete the
files of shares that nobody revoked.

```bash
test -f /opt/zab-files.old/zab-files.service.installed && test ! -e /opt/zab-files.failed &&
  sudo mv -T /opt/zab-files /opt/zab-files.failed &&
  sudo mv -T /opt/zab-files.old /opt/zab-files &&
  sudo install -m 0644 /opt/zab-files/zab-files.service.installed /etc/systemd/system/zab-files.service &&
  sudo systemctl daemon-reload &&
  sudo systemctl restart zab-files &&
  sleep 5 && systemctl is-active zab-files ||
  echo "stopped: ls -d /opt/zab-files* tells where (below)"
# active
grep '^ExecStart=' /etc/systemd/system/zab-files.service
# step 1's line: ExecStart=/opt/zab-files/venv/bin/python /opt/zab-files/workshop/files/server.py
```

Then, still in **A**, needrestart's drop-in (*Library updates*) comes out if the release put back
has none, since that release takes no library update up itself; it prints the drop-in's path,
or `no drop-in`:

```bash
test -f /opt/zab-files/workshop/adminserver/files-host/needrestart.conf || sudo rm -f /etc/needrestart/conf.d/zab.conf
ls /etc/needrestart/conf.d/zab.conf 2>/dev/null || echo "no drop-in"
```

The rollback puts back the release before the running one, which is in `/opt/zab-files.old`: the
release this update's step 1 showed. The `grep` prints step 1's line, and B's curls print what
0.4 printed, `200` and `200 text/html; charset=utf-8`. Leave `/etc/zab-files/zab-files.env`,
which step 3 may have written: a release before #693 ignores it, and the next update reads it.

In **B**:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' "https://$FILES_HOST/_zab/static/files.css"
# what 0.4 printed: 200
curl -sS -o /dev/null -w '%{http_code} %{content_type}\n' -H 'Sec-Fetch-Dest: document' "$URL"
# what 0.4 printed: 200 text/html; charset=utf-8
```

Still in **B**, save what the failed release logged, for an issue, on the laptop; alone,
since ssh may ask for your key's passphrase. The service logs neither SHAs nor tokens; read the
file before you send it:

```bash
ssh -o GlobalKnownHostsFile=/dev/null -o ForwardAgent=no -o ForwardX11=no ubuntu@"$FILES_HOST" \
  "sudo journalctl -u zab-files -u zab-files-staged --since '2 hours ago' --no-pager" > ~/zab-files-update.log
```

**After a first install** (the bootstrap's, *A host without the helper*, below), the release
in `/opt/zab-files.old` has no update helper, and a rollback to it leaves the helper's units
with nothing to run: the timer would fail every minute, and the bootstrap's block refuses a
host with those units and no helper. So on a bootstrapped host, before step 8, once the
rollback's chain has said `active`, root says in A whether the release put back has the
helper:

```bash
sudo sh -c 'cd /opt/zab-files/workshop/adminserver/files-host 2>/dev/null && for f in update.py host.py staged.py switch.py zab-files.service zab-files-update.service zab-files-update.timer zab-files-update.conf; do test -f "$f" || { echo "no helper"; exit 0; }; done && echo "it has the helper" || echo "no helper"'
```

- `it has the helper`: step 8 from its start, as the paragraph after these says.
- Neither (sudo's own line instead): nothing was asked. Change nothing, and find out why sudo
  fails; the timer stays off meanwhile.
- `no helper`: **not** step 8's blocks in A: the timer stays off. Then, to bootstrap the host
  again, with its first install, in A: the helper's units removed, and its state moved aside
  under its own lock, as after an update by hand (that paragraph, below, says what the state
  holds), all but its lock and its record of the requests it took, `taken.jsonl`, which stay
  where they are: with it, the helper never acts twice on one request, as on one that a
  killed apply left served. A command cut midway is run again, and moves the rest:

```bash
sudo rm -f /etc/systemd/system/zab-files-update.service /etc/systemd/system/zab-files-update.timer &&
  sudo systemctl daemon-reload &&
  sudo flock -n /var/lib/zab-files-update/lock sh -c 'S=/var/lib/zab-files-update; ASIDE=$S.aside-$(date -u +%Y%m%dT%H%M%SZ); mkdir -p -m 0700 "$ASIDE" && find "$S" -mindepth 1 -maxdepth 1 ! -name lock ! -name taken.jsonl -exec mv -t "$ASIDE" -- {} +' &&
  echo "a host without the helper" || echo "stopped: the line above says which step failed; no line: a run of the helper holds its lock"
# a host without the helper
```

  Then step 8's two blocks in B, and, when it is time, the bootstrap's block, whose first line
  says `the running release has no update helper`.

Then, once it said `it has the helper`, or on a host not bootstrapped, step 8 from its start
(in A on a host bootstrapped already; then its two blocks in B, which close port 22).
`/opt/zab-files.failed` holds the failed release, for a look; step 1 of the next attempt
removes it.

**If a chain stopped between its two renames,** `ls -d /opt/zab-files*` shows no
`/opt/zab-files`:
- **the switch's,** with `/opt/zab-files.old` and `/opt/zab-files.new`:
  `sudo mv -T /opt/zab-files.old /opt/zab-files` is the whole rollback, since the unit and the
  service weren't changed yet. Then, in any case, `sudo systemctl restart zab-files && sleep 5
  && systemctl is-active zab-files`, which must say `active` (a reboot meanwhile found no code
  to start);
- **the rollback's,** with `/opt/zab-files.failed` and `/opt/zab-files.old`: finish it from its
  second rename on.

```bash
test ! -e /opt/zab-files && test -d /opt/zab-files.failed &&
  sudo mv -T /opt/zab-files.old /opt/zab-files &&
  sudo install -m 0644 /opt/zab-files/zab-files.service.installed /etc/systemd/system/zab-files.service &&
  sudo systemctl daemon-reload &&
  sudo systemctl restart zab-files &&
  sleep 5 && systemctl is-active zab-files ||
  echo "stopped: ls -d /opt/zab-files*"
# active
```

Either way, once `zab-files` is `active` and B's curls print what 0.4 printed (as after the
rollback's chain). Then, after the switch's, which puts back what ran and so changes nothing:
on a host bootstrapped already, step 8's timer block in A, with the status kept (a `broken`
one is what has the helper's next run check the service); then step 8's two blocks in B. After
the rollback's, as after that chain: on a host bootstrapped already, the question of *After a
first install* first; then, once it said `it has the helper`, or on a host not bootstrapped,
step 8 from its start.

## The in-band update's bootstrap (once)

From this step on, Zulip updates the files host (#993): `!upgrade-files` on the admin server
writes a request, and the host's update helper (`workshop/adminserver/files-host/`) takes it,
checks the signed release it names against the host's own `allowed_signers`, stages it, tests
it, switches and rolls back by itself. Nothing reaches the host over SSH. The bootstrap installs
that helper's pieces. It is the last time anyone logs in to the host, apart from break-glass.
A host that runs zab 0.2.18 or later with no helper yet needs no update by hand first (#1139):
the bootstrap installs the release there itself, by that release's own helper (*A host without
the helper*, below).

**Before it:**
- the host runs zab 0.2.18 or later, with the update helper
  (`workshop/adminserver/files-host/update.py`) or without it, as a host last updated by hand
  to 0.2.19: that one gets `RELEASE` first, in the same block (#1139). A host that runs an
  older release is updated by hand first (*Updating a running server*, above): the block
  refuses it before it changes anything;
- its port 22 is open to your address alone (*SSH to the files host*, above: the one command,
  or its blocks), from a terminal B on your laptop. B keeps what it set there, to close the
  port after: `P` and `FR`, and `FSG` with the blocks. It sets `FILES_HOST` itself, for its one
  check after the block (below);
- the scratch repository (`SCRATCH`) exists: **a dedicated one,** private, in the organization
  the host serves, used for nothing else, such as `<org>/zab-files-scratch`. **Never a
  participant's repository,** nor any other that holds work: the block gives the host a deploy
  key with write access to it, and a deploy key's write access is to the whole repository, its
  branches included, not to `refs/zab/` alone. The host's token must read it (§3). *The
  scratch repository*, below, makes it from B and checks first that `gh` can (#1181);
- you hold the dedicated key (BOOTSTRAP §2.1) and know its fingerprint:
  `ssh-keygen -lf ~/.ssh/zab-deployer.pub` prints it, `SHA256:…`;
- in A, **a fresh login as `ubuntu` with that key**, never inside tmux or screen, nor after
  `sudo -i`: `ssh -o GlobalKnownHostsFile=/dev/null -o IdentitiesOnly=yes -o ForwardAgent=no
  -o ServerAliveInterval=30 -i ~/.ssh/zab-deployer ubuntu@<host>`.
  The block checks this session's key, from sshd's own log line for this very connection, before
  it removes every other key from `authorized_keys`, so that the key that logged in logs in
  again. The keepalive is for a host without the helper, where the block is quiet for minutes
  at a time: a network that drops an idle connection would cut it there.
- a test files host has a name as production does, `<its public address, dashed>.sslip.io` (as
  `203-0-113-5.sslip.io`), so that Caddy gets its certificate and the helper's selftest reaches
  it by `https`, as on production.

**The scratch repository, in B** (#1181). `gh`, signed in on the laptop, must be able to make
a private repository in the organization and be admin on it: the block below makes it and turns
off its Actions, and the bootstrap's first paste ends with a deploy key to add to it, which only
an admin of the repository can do, then list. So the block checks that first, before it changes
anything: `gh`'s account is an active owner of the organization (its membership's role reads
`admin`), or the repository is there already with that account admin on it. Otherwise it stops
and names both ways out: sign `gh` in as an owner (`gh auth login`), or have an owner make the
repository as this block does (the `gh repo create` line it prints) and grant this account
Admin on it. A repository that is there already isn't made again, and is taken only as this
block makes it, before anything is changed in it: its description is the block's, it has one
branch, no tag and one commit, whose tree is one `README.md` of at most 200 bytes, holding the
repository's name, its description, or both, and nothing else. So a mistyped `SCRATCH` that
names a participant's repository, or any other that holds work, stops there, its description
and file names not shown, with nothing changed in it. Set its first two lines, `SCRATCH` as
for the bootstrap's block (such as `zab-files-scratch`), then paste it whole:

```bash
FILES_ORG=<org>
SCRATCH=<a private repository in that organization, by its name alone>
( set -euo pipefail
  LC_ALL=C  # bash's own patterns below take ASCII letters and digits alone, whatever the login's locale
  export GH_HOST=github.com  # the host pushes to github.com, whatever host gh would ask
  stop() { echo "stopped: $*"; exit 1; }
  [[ $FILES_ORG =~ ^[A-Za-z0-9]([A-Za-z0-9-]{0,37}[A-Za-z0-9])?$ ]] || stop "FILES_ORG='$FILES_ORG'"
  [[ $SCRATCH =~ ^[A-Za-z0-9_.-]{1,100}$ && $SCRATCH != . && $SCRATCH != .. ]] || stop "SCRATCH='$SCRATCH'"
  KEPT="zab: the files host's selftest pushes here"
  MAKE="gh repo create $FILES_ORG/$SCRATCH --private --add-readme --description \"$KEPT\""
  ME=$(gh api user --jq .login) && [ -n "$ME" ] || stop "gh is signed in as nobody: gh auth login"
  ROLE=$(gh api "orgs/$FILES_ORG/memberships/$ME" --jq '.role + " " + .state' 2>/dev/null) || ROLE=none
  ADMIN=$(gh api "repos/$FILES_ORG/$SCRATCH" --jq .permissions.admin 2>/dev/null) || ADMIN=none
  [ "$ROLE" = "admin active" ] || [ "$ADMIN" = true ] ||
    stop "gh's account $ME can't make $FILES_ORG/$SCRATCH, nor is it admin on it (its role in $FILES_ORG: $ROLE). Either sign gh in as an owner of $FILES_ORG (gh auth login), or have an owner make it ($MAKE) and grant $ME Admin on it; then paste this again. Nothing was changed"
  echo "ok: gh's account $ME is $([ "$ROLE" = "admin active" ] && echo "an owner of $FILES_ORG" || echo "admin on $FILES_ORG/$SCRATCH")"
  MADE=
  if [ "$ADMIN" = none ]; then
    gh repo create "$FILES_ORG/$SCRATCH" --private --add-readme --description "$KEPT" >/dev/null ||
      stop "$FILES_ORG/$SCRATCH can't be made (gh's line above)"
    MADE=1 && echo "made: $FILES_ORG/$SCRATCH"
  fi
  VIS=$(gh repo view "$FILES_ORG/$SCRATCH" --json visibility --jq .visibility) && [ "$VIS" = PRIVATE ] ||
    stop "$FILES_ORG/$SCRATCH is ${VIS:-not read}: the selftest refuses a public repository"
  [ -n "$MADE" ] || {  # there already: taken only as this block makes it
    R="repos/$FILES_ORG/$SCRATCH"
    WHAT=$(gh repo view "$FILES_ORG/$SCRATCH" --json description --jq .description) || WHAT='?'
    BRANCHES=$(gh api "$R/branches" --jq length) || BRANCHES='?'
    TAGS=$(gh api "$R/tags" --jq length) || TAGS='?'
    COMMITS=$(gh api "$R/commits?per_page=2" --jq length) || COMMITS='?'
    ROOT=$(gh api "$R/commits?per_page=1" --jq '.[0].commit.tree.sha') &&
      FILES=$(gh api "$R/git/trees/$ROOT" --jq '[.tree[] | "\(.path) \(.type) \(.mode) \(.size)"] | join(", ")') || FILES='?'
    SMALL=no MORE='?'
    [[ $FILES =~ ^README\.md\ blob\ 100644\ ([1-9][0-9]{0,2})$ ]] && [ "${BASH_REMATCH[1]}" -le 200 ] && SMALL=yes
    [ $SMALL = yes ] && TEXT=$(gh api "$R/contents/README.md" --jq .content | base64 -d) &&
      MORE=$(printf '%s\n' "$TEXT" | tr -d '\r' | awk -v t="# $SCRATCH" -v k="$KEPT" '$0 == t || $0 == k { h++; next } $0 != "" { n++ } END { print n + 0, (h > 0) }') || MORE='?'
    [ "$WHAT|$BRANCHES|$TAGS|$COMMITS|$SMALL|$MORE" = "$KEPT|1|0|1|yes|0 1" ] || {
      SAID=
      [ "$WHAT" = "$KEPT" ] || SAID+="another description, or none read; "
      [ $SMALL = yes ] || SAID+="a tree other than one README.md of 1 to 200 bytes, or none read; "
      [ $SMALL = no ] || [ "$MORE" = "0 1" ] || SAID+="a README that holds more than its name and description, or neither, or none read; "
      stop "$FILES_ORG/$SCRATCH was there already, and isn't as this block makes it: ${SAID}$BRANCHES branches, $TAGS tags and $COMMITS commits on its default branch, where 1, 0 and 1 are asked. Its description and file names aren't shown: it may hold someone's work. Nothing was changed in it"
    }
  }
  gh api -X PUT "repos/$FILES_ORG/$SCRATCH/actions/permissions" -F enabled=false >/dev/null &&
    [ "$(gh api "repos/$FILES_ORG/$SCRATCH/actions/permissions" --jq .enabled)" = false ] ||
    stop "Actions aren't off in $FILES_ORG/$SCRATCH"
  echo "ok: $FILES_ORG/$SCRATCH is private, and its Actions are off" )
# ok: gh's account <you> is an owner of <org>
# made: <org>/<scratch>
# ok: <org>/<scratch> is private, and its Actions are off
```

**The admin server may be offline during the bootstrap,** and need not name this host yet (its
`files_host_url`). A first install reads no request: the deployer names the release.
**Requests are read from step 7 on.** That step starts the helper's unit, whose run reads
`REQUEST_URL`, as every run of the timer does after it, and takes a request that the admin
server serves then: with an `!upgrade-files` approved meanwhile, step 7 is that update, about
7 minutes, and the status the block prints after it is that plan's, with the release it
installed. The block then asks `REQUEST_URL` itself, to say whether it answers. With no request
read (none served, or no answer), the helper's first run still says `ready`, or `done` after a
first install. While the admin server doesn't serve `REQUEST_URL` (stopped, say), every run of
the timer's, a minute or so apart, fails with one line that says why, `zab-files-update: the
request's URL answered …` (an HTTP error other than 404, or `malformed HTTP`), `… can't be
read: …` or `… took over 30 s`, beside systemd's own lines for a failed run: nothing is to be
put right, and the first run once it answers reads requests again (#1360). Lines that go on
while that server runs are `REQUEST_URL`'s, or its Caddy's, to put right, as step 7's
`warning: …` says; and a success that is no request, as an HTML page or an empty 204, is said
otherwise (`zab-files-update: unread: the request is not JSON`, say), and stops step 7 before
that warning (Codex rounds 1 and 2 on #1373). Run again later, the status keeps the last plan's end
(`refused`, `rolled back: …`, `done`…), which the block takes as well, after a run that worked
or failed only to read its request: never after one that failed otherwise, whose status may be
the run before's. For that run, the block stops the timer, and waits up to a minute for a run of
the timer's under way to end; it starts the timer again whatever happens. On a host bootstrapped
already it stops the timer before step 3 too, and on any host it waits there for a run under
way or queued, so that no update reads step 4's files as they are rewritten, or switches the
release that steps 5 and 6 read (#1164).

**The bootstrap: one block.** Set its first eight lines, then paste it whole in A. It runs in a
subshell, so `stopped: …` ends the block, never your session. It checks every value, as strictly
as the helper does, before it changes anything, and stops at the first step that fails, before
anything after it changes. It can run again: a step that is done already says `ok` and changes
nothing, Caddy included. Caddy's step is done once Caddy has served `files.css` after a restart
with the release's Caddyfile: a paste cut after that file is in place and before then (a lost
connection, Ctrl-C) leaves `/etc/caddy/Caddyfile.restart-pending` beside it, and the next paste
restarts Caddy and checks it, as the cut one would have (#1167).
- `FILES_HOST`: the host's name, `<host>`.
- `SCRATCH`: that dedicated scratch repository, by its name alone. The host pushes there with
  a key of its own, which the block makes.
- `REQUEST_URL`: the admin server's address for the request, `https://<admin server>/_zab/files-host/request.json`
  (ADMIN §1.6). A test files host alone, with `RELEASE_KIND=rc`, may take plain `http`.
- `DEDICATED_FP`: your dedicated key's fingerprint, `SHA256:…`.
- `RELEASE_KIND`: `final`. A test files host takes `rc`.
- `RELEASE`: the release a host without the helper gets, `vX.Y.Z`: the one the admin server
  runs (`!version`), which must be one with the first install, 0.2.24 or later. An admin
  server that still runs an older one is upgraded first: the block checks the tag for its
  `first.py` before it changes anything. A host that has the helper keeps what it runs; the
  block checks the name's form there, and no more. A bootstrapped host caught in one of its
  own updates installs nothing either: between the helper's two renames the block stops at
  once; at any other point it stops the timer and waits up to a minute for that update to end,
  before step 3 writes anything, and stops there if it still runs, with nothing from step 3 on
  changed (#1164): paste again once it has ended (an update takes about 7 minutes, its checks
  running minutes after its switch). From that stop on, no run of the timer's starts before
  step 7's own, so a request approved just before the paste, or during it, is taken at step 7
  (*Requests are read from step 7 on*, above), never under steps 4 to 6, which could rewrite
  the files it verifies with, or install the new release's Caddyfile under a check that then
  rolls the release back. Nothing is to be checked, or held back, by hand before a paste.
- `PUBLIC_REPO`: the public zab repository's HTTPS address, which the host fetches releases from
  anonymously (README's install line).
- `ALLOWED`: the maintainer's line of SECURITY.md, as below. The host verifies every release
  against it, and no release changes it.

```bash
FILES_HOST=<host>
SCRATCH=<a private repository in that organization, by its name alone>
REQUEST_URL=<the admin server's request URL>
DEDICATED_FP=<your dedicated key's fingerprint, SHA256:…>
RELEASE_KIND=final
RELEASE=<the release a host without the update helper gets, vX.Y.Z>
PUBLIC_REPO=<the public zab repository's HTTPS address, https://github.com/OWNER/REPO.git>
ALLOWED='drew@math.mit.edu namespaces="git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFn751Mjzz953Fef520ptf66Acjv5XMPiFX/rCngmeFx'
( set -euo pipefail
  LC_ALL=C  # bash's own patterns below take ASCII letters and digits alone, whatever the login's locale
  R=${ZAB_BOOTSTRAP_ROOT-}  # empty: the offline test alone sets it (tests/workshop/files/test_bootstrap.py)
  U=https://$FILES_HOST
  H=$R/opt/zab-files/workshop/adminserver/files-host
  T=$R/var/lib/zab-files-update/first-install  # a first install's mark, with its release's helper
  stop() { echo "stopped: $*"; exit 1; }
  # A question of root's is told by its answer, `yes` or `no`: the command's own exit, 0 or 1. A
  # sudo that fails gives neither, nor does a command that couldn't tell (cmp's 2), and the
  # block stops there: taken for either answer, a failure would send it a way the host isn't
  # on (a first install on a host that keeps what it runs; a key or a backup made again)
  asked() {
    local said
    said=$(sudo sh -c '"$@"; case $? in 0) echo yes ;; 1) echo no ;; *) echo failed ;; esac' sh "$@") &&
      [[ $said == yes || $said == no ]] ||
      stop "no answer to \`$*\` (it failed, or sudo did): nothing was done on a guess, and nothing after it changed; paste again"
    [ "$said" = yes ]
  }
  # The selftest's public key, in PUB: the half its own user derives from the private file,
  # which is the key its ssh offers GitHub, with this block's comment. Never id_ed25519.pub:
  # beside a private key that was put back or replaced by hand, that file is another key's, or
  # missing, and the key printed would not be the one to add
  pubkey() {
    local half one='^(ssh-ed25519 [A-Za-z0-9+/]{1,200}={0,2})( .*)?$'
    half=$(sudo -u zab-files-selftest ssh-keygen -y -P '' -f "$R/etc/zab-files/selftest/id_ed25519" </dev/null) &&
      [[ $half =~ $one ]] ||
      stop "zab-files-selftest can't derive the selftest's public key from its private one ($R/etc/zab-files/selftest/id_ed25519), as ssh-keygen's line above says, or sudo failed: no key to add was printed"
    PUB="${BASH_REMATCH[1]} zab-files-selftest@$FILES_HOST"
  }
  # A run of the helper's under way ended, within a minute: its unit inactive or failed, with no
  # job pending, as a start the timer queued behind network-online.target is (no answer: not).
  # Both in one answer of systemd's, as the timer's below (Codex on #1297): a oneshot's start
  # job stays through activating, so two reads were safe here, and one keeps them alike.
  # systemd prints the two in its own order, ActiveState then Job, whatever the order of the
  # -p options (systemd 255.4: #1305's trial 0), and both reads' patterns take that order. Were
  # it ever to change, neither would match: the timer left running, and this wait never ending,
  # so the paste stops after a minute, rather than go on wrong: before step 3, with nothing
  # written, on a host with the helper's units; on a first install, at step 7's wait, its timer
  # then enabled, as every way out from step 7 leaves it, and the status not checked
  idle() {
    for i in {1..61}; do
      [ "$i" -le 60 ] || stop "a run of zab-files-update.service is still under way after a minute: paste again once it ends (systemctl status zab-files-update)"
      NOW=$(systemctl show -p ActiveState -p Job zab-files-update.service) || NOW=
      case $NOW in $'ActiveState=inactive\nJob=' | $'ActiveState=failed\nJob=') break ;; esac
      sleep 1
    done
  }
  # The helper's timer stopped, then its run waited for. Its callers set first the clean-up that
  # starts the timer again on every way out
  quiet() {
    sudo systemctl stop zab-files-update.timer
    idle
  }
  # One paste at a time: this block's own lock, from before it looks at anything until it ends.
  # In ubuntu's own ~/.ssh, and 0600: no other account can open the file, which is all that
  # holding an flock on it takes
  exec 9>>"$R$HOME/.ssh/zab-files-bootstrap.lock"
  chmod 0600 "$R$HOME/.ssh/zab-files-bootstrap.lock"
  flock -n 9 || stop "another paste of this block is at work on this host, and this one changed nothing: wait for it to end, then paste again"
  # 1. the values, as the helper checks them (update.py), and what runs
  LABEL='[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
  [[ ${#FILES_HOST} -le 253 && $FILES_HOST =~ ^$LABEL(\.$LABEL)*$ ]] || stop "FILES_HOST='$FILES_HOST'"
  [[ $SCRATCH =~ ^[A-Za-z0-9_.-]{1,100}$ && $SCRATCH != . && $SCRATCH != .. ]] || stop "SCRATCH='$SCRATCH'"
  [[ $RELEASE_KIND =~ ^(final|rc)$ ]] || stop "RELEASE_KIND='$RELEASE_KIND'"
  [[ $RELEASE =~ ^v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(rc(0|[1-9][0-9]{0,5}))?$ ]] || stop "RELEASE='$RELEASE'"
  [[ $RELEASE != *rc* || $RELEASE_KIND == rc ]] || stop "RELEASE='$RELEASE': a release candidate, and RELEASE_KIND is final"
  [[ $REQUEST_URL =~ ^https?://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?/[A-Za-z0-9._~/-]{0,200}$ ]] ||
    stop "REQUEST_URL='$REQUEST_URL'"
  [[ $REQUEST_URL == https://* || $RELEASE_KIND == rc ]] || stop "REQUEST_URL: https (http on an rc test host alone)"
  [[ $PUBLIC_REPO =~ ^https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}\.git$ ]] || stop "PUBLIC_REPO='$PUBLIC_REPO'"
  [[ $DEDICATED_FP =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]] || stop "DEDICATED_FP='$DEDICATED_FP'"
  # ALLOWED is one signer's line, whole, and its key the pinned one. What is fingerprinted is
  # what is written, below: a value of several lines would name a second signer, whose tag a
  # first install would take, and run as root
  ONE='^[A-Za-z0-9_.+-]{1,100}@[A-Za-z0-9_.-]{1,100} namespaces="git" (ssh-ed25519 [A-Za-z0-9+/]{1,200}={0,2})$'
  [[ $ALLOWED =~ $ONE ]] || stop "ALLOWED is not one signer's line, and no more: <principal> namespaces=\"git\" ssh-ed25519 <key>"
  SIGNERS=${BASH_REMATCH[0]} KEY=${BASH_REMATCH[1]}
  SIGNER=$(printf '%s\n' "$KEY" | ssh-keygen -lf - | cut -d' ' -f2) &&
    [ "$SIGNER" = SHA256:gTGOWot/5rxMwPKceRsy7CGeDWQMLK/LvuDeq0xzQds ] || stop "ALLOWED is not SECURITY.md's line"
  # A first install at work in its own unit (#1148), which a paste whose session was lost
  # started: this paste changes nothing beside it. A oneshot is `activating` while it runs,
  # and `inactive` but loaded while its start is queued; one that failed stays loaded,
  # `failed`, until the next first install unloads it, and one that ended well goes
  AT=$(systemctl show -p ActiveState --value zab-files-first-install.service) &&
    LOADED=$(systemctl show -p LoadState --value zab-files-first-install.service) ||
    stop "systemctl can't say whether a first install is at work: nothing was changed; paste again"
  case $AT:$LOADED in failed:* | inactive:not-found) ;; *)
    stop "a first install is at work on this host, in zab-files-first-install.service ($AT, $LOADED), and this paste changed nothing: follow it (sudo journalctl -u zab-files-first-install -f -o cat), then paste again once it has ended" ;;
  esac
  FIRST=  # why the release is installed first, on a host without the helper (#1139)
  # Decided here, and read from FIRST everywhere after:
  # - a first install's mark: one began here and didn't end, whatever /opt/zab-files holds now;
  # - no mark, the helper's files all there: a host that has the helper, which keeps what it runs;
  # - no mark, a file of the helper's missing: a host without the helper, unless the helper's
  #   own units are installed, which step 5 alone does, on a host that had the helper. There
  #   an update of the helper's is between its two renames (/opt/zab-files is in .old), under
  #   way or cut, which this block's lock doesn't keep out, and the helper's next run puts it
  #   back. A first install there would put RELEASE on a host that keeps what it runs: a stop.
  #   And a host without the helper has a release in /opt/zab-files: with no directory there,
  #   an update by hand is between its renames, and nothing runs for a first install to take on
  HELPER=whole
  for f in update.py host.py staged.py switch.py zab-files.service zab-files-update.service zab-files-update.timer zab-files-update.conf; do
    asked test -f "$H/$f" || HELPER=
  done
  if asked test -e "$T"; then
    FIRST="a first install before this one didn't end"
    [ -n "$HELPER" ] || FIRST="the running release has no update helper"
  elif [ -z "$HELPER" ]; then
    ! asked test -e "$R/etc/systemd/system/zab-files-update.service" ||
      stop "this host has the update helper's units already, and /opt/zab-files holds no helper now: an update of the helper's own is between its renames, under way or cut, and its next run puts the release back (the timer's, within a minute, or now: sudo systemctl start zab-files-update.service; then sudo journalctl -u zab-files-update -n 30). Nothing was changed, and no first install is made here: paste again once /opt/zab-files is back. If its release was put there by hand and has no helper, update it by hand first (Updating a running server, above)"
    asked test -d "$R/opt/zab-files" ||
      stop "/opt/zab-files is no directory, and no first install began here: an update by hand between its renames? Finish it, or put the release back (Rollback, above: its last paragraph), then paste again. Nothing was changed"
    FIRST="the running release has no update helper"
  fi
  echo "ok: the values, and ${FIRST:-the running release has the helper}${FIRST:+: $RELEASE is installed first}"
  # 2. this connection logged in with the dedicated key, which authorized_keys holds once
  read -r CLIENT PORT _ <<<"${SSH_CONNECTION:-}"
  LOGIN=$(sudo journalctl -t sshd -t sshd-session -o cat --no-pager --since -2d |
    grep -F "Accepted publickey for $USER from $CLIENT port $PORT ssh2: " | tail -n 1 | awk '{print $NF}') || LOGIN=
  [ "$LOGIN" = "$DEDICATED_FP" ] ||
    stop "this session logged in with ${LOGIN:-a key sshd's log doesn't name}, not $DEDICATED_FP: a fresh login as ubuntu with the dedicated key, then paste again"
  AK=$R$HOME/.ssh/authorized_keys
  KEEP=$(while IFS= read -r line || [ -n "$line" ]; do
    FP=$(printf '%s\n' "$line" | ssh-keygen -lf - 2>/dev/null | cut -d' ' -f2) || FP=
    [ "$FP" != "$DEDICATED_FP" ] || printf '%s\n' "$line"
  done <"$AK")
  HOLDS=$(printf '%s' "$KEEP" | grep -c .) && [ "$HOLDS" = 1 ] ||
    stop "$AK holds the dedicated key ${HOLDS:-0} times, not once, or its lines couldn't be counted"
  echo "ok: this session's key is the dedicated key, $DEDICATED_FP"
  # A host without the helper (#1139), in two parts. First, before anything changes: RELEASE's
  # tag, fetched from PUBLIC_REPO anonymously and verified here against ALLOWED, as the helper
  # fetches and verifies one (update.fetch, tagcheck.verify). Nothing of it is read before its
  # signature holds, and the release's own helper does both again before it installs (below).
  # Then that release's first.py, run as ubuntu, says whether what runs is a release it takes
  if [ -n "$FIRST" ]; then
    W=$(mktemp -d)
    trap 'rm -rf "$W"' EXIT
    mkdir "$W/home" "$W/temp" "$W/repo.git" "$W/copy"
    printf '%s\n' "$SIGNERS" >"$W/allowed_signers"
    # git with no configuration but its own, within the helper's 300 s (tagcheck.py). timeout
    # runs it in a process group of its own, so that the time's end takes what git started too
    # (git-remote-https); the terminal's Ctrl-C doesn't reach that group, so the block waits
    # for it with `wait`, which an interrupt ends at once. And without the descriptor of this
    # block's lock (9), which nothing of git's then holds
    g() {
      timeout -k 10 300 env -i PATH=/usr/bin:/bin HOME="$W/home" TMPDIR="$W/temp" LANG=C.UTF-8 LC_ALL=C GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
        GIT_NO_REPLACE_OBJECTS=1 GIT_LITERAL_PATHSPECS=1 GIT_TERMINAL_PROMPT=0 /usr/bin/git -C "$W/repo.git" "$@" 9>&- &
      wait $!
    }
    g init -q --bare --template=
    # git archive's attributes, all off, as the helper's own repository has them (update.py's
    # ATTRIBUTES): no .gitattributes of the release leaves a file out of what root runs from
    # the copy below, or rewrites one
    mkdir "$W/repo.git/info"
    echo '* -export-subst -export-ignore -ident -text -eol -filter -working-tree-encoding' >"$W/repo.git/info/attributes"
    # That release's helper alone, from the verified commit, into $1 (with `sudo` as $2: as
    # root). Plain files and directories alone, as deploy.sh takes its payload: a link in the
    # release is signed as a link's text, and Python would follow it to a file of this host's;
    # a scan that fails has looked through nothing
    take() {
      g -c tar.umask=0022 archive --format=tar "$COMMIT" -- workshop/adminserver/files-host workshop/adminserver/github-known-hosts \
        src/zab/__init__.py src/zab/admin/__init__.py src/zab/admin/tagcheck.py |
        "${@:2}" tar -x --no-same-owner --no-same-permissions -C "$1" &&
        ODD=$("${@:2}" find "$1" ! -type f ! -type d -print -quit) && [ -z "$ODD" ]
    }
    NOHELPER="$RELEASE's first install can't be taken: its archive or its extraction failed, as the lines above say, or its helper holds a link or something else that is no file or directory, or couldn't be looked through"
    FROM=$PUBLIC_REPO VIA=https
    [ -z "$R" ] || { FROM=$R/public.git VIA=file; }  # the offline test's repository, in GitHub's place
    g -c fetch.fsckObjects=true -c transfer.fsckObjects=true -c protocol.allow=never -c "protocol.$VIA.allow=always" \
      -c credential.helper= -c http.followRedirects=false -c http.sslVerify=true fetch --quiet --no-tags \
      --no-write-fetch-head --no-recurse-submodules "$FROM" "+refs/tags/$RELEASE:refs/fetched/$RELEASE" ||
      stop "the fetch of $RELEASE from $FROM failed, or took over 300 s"
    OBJ=$(g rev-parse --verify --quiet "refs/fetched/$RELEASE") || stop "$RELEASE: no such tag in $FROM"
    KIND=$(g cat-file -t "$OBJ") && [ "$KIND" = tag ] || stop "$RELEASE: a lightweight tag, which has no signature"
    SAID=$(g -c gpg.format=ssh -c "gpg.ssh.allowedSignersFile=$W/allowed_signers" -c gpg.ssh.program=/usr/bin/ssh-keygen \
      -c gpg.program=false -c gpg.x509.program=false verify-tag "$OBJ" 2>&1) && [[ $SAID == *'Good "git" signature for '* ]] ||
      stop "$RELEASE: not signed by ALLOWED's key"
    HEADER=$(g cat-file tag "$OBJ" | awk '/^$/ { body = 1 } !body') || stop "$RELEASE: its tag can't be read"
    field() { printf '%s\n' "$HEADER" | sed -n "s/^$1 //p"; }
    NAMED=$(field tag) && [ "$NAMED" = "$RELEASE" ] ||
      stop "refs/tags/$RELEASE holds a tag object named otherwise: a renamed ref is refused"
    COMMIT=$(field object) && OF=$(field type) && [[ $OF == commit && $COMMIT =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] ||
      stop "$RELEASE: not a tag of a commit"
    VERSIONS=$(g cat-file blob "$COMMIT:pyproject.toml" | grep -cxF "version = \"${RELEASE#v}\"") && [ "$VERSIONS" -ge 1 ] ||
      stop "$RELEASE: its pyproject.toml has another version"
    # And a release that installs itself: one before the first install verifies as well, and
    # would leave the selftest's account, the configuration and a mark here before it failed,
    # at every paste. By the tree's own listing: a name for "there", nothing for "not", and a
    # git that fails is neither
    FIRST_PY=workshop/adminserver/files-host/first.py
    HAS=$(g ls-tree --name-only "$COMMIT" -- "$FIRST_PY") || stop "$RELEASE: its files can't be listed"
    [ "$HAS" = "$FIRST_PY" ] ||
      stop "$RELEASE has no first install ($FIRST_PY): the admin server must first run a release that has one, 0.2.24 or later, and RELEASE name it. Nothing was changed"
    echo "ok: $RELEASE is tag $OBJ of commit $COMMIT, signed by ALLOWED's key"
    # What runs is a release a first install takes: 0.2.18 or later, which a candidate of
    # 0.2.18 is not. Asked of that release's own first.py (its FLOOR, by the tag checks' own
    # order of releases), as ubuntu, from this paste's temporary directory, before anything
    # changes: a rollback to an older release couldn't be checked
    take "$W/copy" || stop "$NOHELPER: nothing was changed"
    # And a first install that runs in a unit of its own, the one step 1 asks after (#1148):
    # a candidate of 0.2.24 from before it has a first.py that installs in this session
    UNIT=$(/usr/bin/python3 -I -B -S "$W/copy/workshop/adminserver/files-host/first.py" --unit) &&
      [ "$UNIT" = zab-files-first-install ] ||
      stop "$RELEASE's first install doesn't run in a unit of its own, zab-files-first-install (first.py --unit; its line above, if it printed one): name a release whose does, 0.2.24 or later. Nothing was changed"
    /usr/bin/python3 -I -B -S "$W/copy/workshop/adminserver/files-host/first.py" --floor "$R/opt/zab-files" ||
      stop "no first install of $RELEASE is made here, as the line above says: nothing was changed"
    # python3-venv, which the install's venv needs: where dpkg-query doesn't say it is
    # installed, with the update by hand's step 2's own command: from the host's APT sources,
    # or a package left unpacked there, which apt configures. The line says that apt-get
    # installed it, and no more: neither source is checked.
    # Only now that the tag and the floor hold: a refusal before changes nothing. needrestart
    # restarts nothing (zab-files keeps what it loaded); apt removes no package (--no-remove:
    # it stops instead) and keeps a configuration file changed here (--force-confold), with no
    # prompt. The install waits up to 300 s for dpkg's locks, which unattended-upgrades holds
    # while it installs; `apt-get update` waits for none, and stops at once while another apt
    # holds the lists' lock, before anything is installed. Then asked again: apt-get's exit
    # alone is not taken for it. By the package's own state, whatever its selection (a held one
    # is `hold ok installed`)
    VENV=$(dpkg-query -W -f='${db:Status-Status}' python3-venv 2>/dev/null) && [ "$VENV" = installed ] || {
      { sudo apt-get update -q && sudo env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l \
          apt-get install -y -q --no-remove -o Dpkg::Options::=--force-confold \
          -o DPkg::Lock::Timeout=300 python3-venv; } ||
        stop "python3-venv isn't installed, and apt-get couldn't install it, as its lines above say: the first install hasn't started; paste again once apt works"
      VENV=$(dpkg-query -W -f='${db:Status-Status}' python3-venv 2>/dev/null) && [ "$VENV" = installed ] ||
        stop "python3-venv isn't installed, though apt-get ended well: the first install hasn't started; dpkg-query -W python3-venv says what is there"
      echo "ok: python3-venv, installed with apt-get"
    }
  fi
  # Before anything here is written (#1164): the helper's timer stopped where it runs (on a
  # host bootstrapped already, or disabled, as a `disable --now` cut midway leaves it), or its
  # start is pending (a job queued behind its dependencies, as at a boot: the stop cancels it,
  # and the way out starts it); and
  # wherever its units are, a run of the helper's at work or queued waited for, as at step 7.
  # An update the timer started, for a request approved just before the paste, would read step
  # 4's files while they are rewritten, and switch the release that steps 5 and 6 read; one
  # that a paste cut at step 7 left at work runs with the timer never enabled. From that stop
  # on, every way out starts the timer again, enabled or not as it was; a timer that was
  # stopped stays so until step 7, whoever stopped it. A host whose units step 5 never
  # installed (its timer's state empty: a first install's, or a paste's that stopped before
  # step 5) has no run to stop or wait for. Its state and its job in one answer, as idle's
  STOPPED=
  ENABLED=$(systemctl show -p UnitFileState --value zab-files-update.timer) &&
    TIMER=$(systemctl show -p ActiveState -p Job zab-files-update.timer) ||
    stop "systemctl can't say whether the helper's timer is enabled, or runs: nothing from step 3 on was changed; paste again"
  case $TIMER in $'ActiveState=active\n'* | *$'\nJob='[0-9]*)
    STOPPED=1
    trap 'sudo systemctl start zab-files-update.timer >/dev/null 2>&1 || true' EXIT
    trap 'exit 1' INT TERM HUP
    sudo systemctl stop zab-files-update.timer
    ;;
  esac
  [ -z "$ENABLED" ] || idle
  # 3. the selftest's user and group, and its deploy key, made here: its private half stays
  getent passwd zab-files-selftest >/dev/null || {
    [ $? = 2 ] || stop "getent can't say whether zab-files-selftest exists (its exit is 2 for no such user)"
    sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin zab-files-selftest
  }
  # /etc/zab-files is root's 0700 (§3): 0711 lets that user reach its own key by name, and no
  # one list it; the token stays root's 0600
  sudo chmod 0711 "$R/etc/zab-files"
  sudo install -d -m 0700 -o zab-files-selftest -g zab-files-selftest "$R/etc/zab-files/selftest"
  asked test -f "$R/etc/zab-files/selftest/id_ed25519" ||
    sudo -u zab-files-selftest ssh-keygen -q -t ed25519 -N '' -C "zab-files-selftest@$FILES_HOST" -f "$R/etc/zab-files/selftest/id_ed25519"
  echo "ok: zab-files-selftest and its key"
  # 4. update.toml and allowed_signers, root's
  { printf 'host = "%s"\nrelease = "%s"\nrepo = "%s"\nrequest = "%s"\nscratch = "%s"\n' \
      "$FILES_HOST" "$RELEASE_KIND" "$PUBLIC_REPO" "$REQUEST_URL" "$SCRATCH"
    [[ $REQUEST_URL != http://* ]] || echo 'allow_http_request = true'  # a test host's alone
  } | sudo tee "$R/etc/zab-files/update.toml" >/dev/null
  printf '%s\n' "$SIGNERS" | sudo tee "$R/etc/zab-files/allowed_signers" >/dev/null
  sudo chmod 0644 "$R/etc/zab-files/update.toml" "$R/etc/zab-files/allowed_signers"
  echo "ok: update.toml and allowed_signers"
  # Second: that release's helper alone, taken from the verified tag, installs the release as
  # root, in a unit of its own with the update unit's limits (first.py: its own fetch and
  # checks of the tag, the staging, the staged checks, the switch, the checks after it, the
  # rollback by itself). $T is there from here until a first install ends 0, whatever cuts
  # this block or the next, and whatever else first.py says: a paste after goes through
  # first.py again, which puts a cut switch right and asks the key again. Each paste takes a
  # copy of its own, and removes no other's: an install that a paste before began, and that
  # still runs, keeps the files it runs from
  if [ -n "$FIRST" ]; then
    sudo install -d -m 0711 "$R/var/lib/zab-files-update"
    sudo install -d -m 0755 "$T"
    C=$(sudo mktemp -d "$T/release.XXXXXXXX")
    take "$C" sudo || {
      sudo rm -rf "$C"
      stop "$NOHELPER: nothing of it was run as root"
    }
    # root's, and read by all whatever the umask here: zab-files-selftest's ssh reads GitHub's
    # host keys in it; no mode of the archive's is taken as it is
    sudo chmod -R u=rwX,go=rX "$C"
    # first.py starts the install as zab-files-first-install.service, relays its lines and ends
    # with its exit. A session lost from here on, or Ctrl-C, ends this block and that relay
    # alone: the block's shell runs its EXIT trap, which removes $W, and nothing after this
    # line runs. The unit, which systemd started outside this session, goes on to its end with
    # $C, under $T, never $W. A paste while it runs stops at step 1, having changed nothing;
    # the paste after that end goes through first.py again
    # needrestart restarts none of the install's units meanwhile (*Library updates*): the
    # drop-in, from the copy root runs, where that release has one; kept after it only if the
    # release that runs then has one
    [ ! -f "$C/workshop/adminserver/files-host/needrestart.conf" ] ||
      sudo install -D -m 0644 "$C/workshop/adminserver/files-host/needrestart.conf" "$R/etc/needrestart/conf.d/zab.conf"
    RC=0
    sudo /usr/bin/python3 -I -B -S "$C/workshop/adminserver/files-host/first.py" "$RELEASE" "$OBJ" || RC=$?
    # ...but never while its unit may still run (first.py may return 1 before it ends), nor when
    # systemctl can't say: step 1's question, the unit gone or failed
    AT=$(systemctl show -p ActiveState --value zab-files-first-install.service) &&
      LOADED=$(systemctl show -p LoadState --value zab-files-first-install.service) &&
      case $AT:$LOADED in failed:* | inactive:not-found) true ;; *) false ;; esac &&
      sudo sh -c 'test -f "$1" || rm -f "$2"' sh "$H/needrestart.conf" "$R/etc/needrestart/conf.d/zab.conf" || :
    if [ "$RC" = 3 ]; then  # the key can't push yet: nothing was tried, and its own copy goes
      sudo rm -rf "$C"
      pubkey
      echo "the selftest's deploy key, for $SCRATCH's deploy keys, with write access:"
      echo "$PUB"
      stop "that key can't push to $SCRATCH yet: add it on GitHub (the repository's Settings, Deploy keys, Allow write access), then paste again"
    fi
    # an exit other than 0 and 3 tells nothing of where the release is: first.py's own line does
    [ "$RC" = 0 ] || stop "the first install of $RELEASE stopped with exit $RC: first.py's own line above, if it printed one, says why. No step after it was run. Paste again once what that line names is put right, or has ended"
    sudo rm -rf "$T"
    rm -rf "$W"
    trap - EXIT
    echo "ok: $RELEASE runs, installed by its own helper"
  fi
  # 5. the units, from the running release's privileged copies; the service's own, the same
  sudo install -m 0644 "$H/zab-files-update.service" "$H/zab-files-update.timer" "$R/etc/systemd/system/"
  sudo install -m 0644 "$H/zab-files-update.conf" "$R/etc/tmpfiles.d/zab-files-update.conf"
  sudo systemd-tmpfiles --create "$R/etc/tmpfiles.d/zab-files-update.conf"
  if ! asked cmp -s "$H/zab-files.service" "$R/etc/systemd/system/zab-files.service"; then
    sudo install -m 0644 "$H/zab-files.service" "$R/etc/systemd/system/zab-files.service"
    sudo systemctl daemon-reload && sudo systemctl restart zab-files && sleep 5
    systemctl is-active --quiet zab-files || stop "zab-files didn't restart: journalctl -u zab-files"
  fi
  # needrestart restarts no zab unit, which would cut an update (*Library updates*): its drop-in,
  # from the running release's copy, where that release has one
  if asked test -f "$H/needrestart.conf"; then
    sudo install -D -m 0644 "$H/needrestart.conf" "$R/etc/needrestart/conf.d/zab.conf"
  else  # nor does that release take an update up itself: needrestart restarts it, as before
    sudo rm -f "$R/etc/needrestart/conf.d/zab.conf"
    echo "note: the running release has no needrestart.conf, which this block installs from a release that has one (*Library updates*)"
  fi
  echo "ok: the units, and zab-files.service is the release's privileged copy"
  # 6. Caddy's file with the status path: kept, validated, restarted, checked, put back on failure.
  # A mark, $CF.restart-pending, is there from before the new file is put in place until Caddy
  # has restarted with it and served files.css (#1167): a paste cut between the two leaves the
  # release's file under a Caddy that runs the one before, and the next paste restarts and
  # checks it as this one would have, rather than taking the file on disk for what Caddy runs
  CF=$R/etc/caddy/Caddyfile
  NEW=$(mktemp)
  # The clean-up's choice to start the timer again is made here, never in the trap: with
  # bash 5.2, a trap run as a hangup ends the shell takes the status of the command the hangup
  # cut for its first command's. A test there could start a timer this paste never stopped, and
  # under set -e a first command alone would end the trap: it is a `|| …` list, or the only one
  # (#1374)
  if [ -n "$STOPPED" ]; then
    trap 'sudo systemctl start zab-files-update.timer >/dev/null 2>&1 || true; rm -f "$NEW"; sudo rm -f "$CF.new"' EXIT
  else
    trap 'rm -f "$NEW" || :; sudo rm -f "$CF.new"' EXIT
  fi
  sed "s/^files\.mathagents\.org {/$FILES_HOST {/" "$R/opt/zab-files/workshop/files/Caddyfile" >"$NEW"
  if asked cmp -s "$NEW" "$CF" && ! asked test -e "$CF.restart-pending"; then
    # the file on disk proves no service: files.css is asked for here too, as after a change
    curl -fsS --max-time 20 --retry 5 --retry-all-errors --retry-delay 2 -o /dev/null "$U/_zab/static/files.css" ||
      stop "Caddy runs the release's Caddyfile already, but $U/_zab/static/files.css doesn't answer: zab-files or Caddy is down (systemctl status zab-files caddy; sudo journalctl -u zab-files -n 30); nothing after step 5 changed"
    echo "ok: Caddy runs the release's Caddyfile already, and serves files.css"
  else
    SAID=$(sudo caddy validate --adapter caddyfile --config "$NEW" 2>&1) ||
      stop "the new Caddyfile doesn't validate: $(printf '%s' "$SAID" | tail -n 3)"
    # the first run's copy is the original: a rerun keeps it
    asked test -e "$CF.before-bootstrap" || sudo cp -p "$CF" "$CF.before-bootstrap" ||
      stop "$CF can't be kept: nothing changed"
    # the mark, then the file, by a rename in its directory: $CF is never missing nor half
    # written, nor the release's with no mark until Caddy has served files.css with it
    { sudo touch "$CF.restart-pending" && sudo install -m 0644 "$NEW" "$CF.new" && sudo mv -f "$CF.new" "$CF"; } ||
      stop "$CF can't be replaced; it is as it was, or else: sudo cp -p $CF.before-bootstrap $CF"
    # restart, never reload: with `admin off`, a reload fails (§2)
    if ! { sudo systemctl restart caddy && systemctl is-active --quiet caddy &&
        curl -fsS --max-time 20 --retry 5 --retry-all-errors --retry-delay 2 -o /dev/null "$U/_zab/static/files.css"; }; then
      { sudo install -m 0644 "$CF.before-bootstrap" "$CF.new" && sudo mv -f "$CF.new" "$CF"; } ||
        stop "Caddy didn't serve files.css with the new Caddyfile, and the old one can't be put back: sudo cp -p $CF.before-bootstrap $CF"
      sudo systemctl restart caddy ||
        stop "Caddy didn't serve files.css with the new Caddyfile, nor restart with the old one, which is back: journalctl -u caddy"
      stop "Caddy didn't serve files.css with the new Caddyfile: the old one is back (journalctl -u caddy)"
    fi
    sudo rm -f "$CF.restart-pending"
    echo "ok: Caddy runs the release's Caddyfile, and serves files.css"
  fi
  # 7. the timer, and one run now, which says `ready` (with no request read), or, run again,
  # keeps the last plan's end (`refused`, `rolled back: …`, `done`…); checked at its URL. A
  # status is taken after this step's own run alone: one that worked, or that failed only to
  # read its request (no answer from the admin server: still ready), never a run before's: the
  # timer stops, and a run of its under way ends, before that start (before step 3 already,
  # on a host bootstrapped before). On every way out from here, a `stopped:` included, the
  # timer runs again
  sudo systemctl daemon-reload
  trap 'sudo systemctl enable --now zab-files-update.timer >/dev/null 2>&1 || true; rm -f "$NEW"; sudo rm -f "$CF.new"' EXIT
  trap 'exit 1' INT TERM HUP
  quiet
  BEFORE=$(systemctl show -p InvocationID --value zab-files-update.service) ||
    stop "systemctl can't name zab-files-update.service's last run: paste again"
  UNREAD=
  if ! JOB=$(sudo systemctl start zab-files-update.service 2>&1); then  # its own "Job for … failed"
    RUN=$(systemctl show -p InvocationID --value zab-files-update.service) || RUN=
    sudo journalctl --sync >/dev/null 2>&1 || true
    { [[ $RUN =~ ^[0-9a-f]{32}$ && $RUN != "$BEFORE" ]] &&
      sudo journalctl "_SYSTEMD_INVOCATION_ID=$RUN" -o cat --no-pager |
      grep "^zab-files-update: the request's URL " >/dev/null; } || {
      printf '%s\n' "$JOB" >&2  # said here alone: a run that only couldn't read its request is the next line's
      stop "zab-files-update.service failed, and not for its request's URL: journalctl -u zab-files-update"
    }
    UNREAD=" (its run couldn't read its request: REQUEST_URL is checked next)"
  fi
  sudo systemctl enable --now zab-files-update.timer
  STATUS=$(curl -fsS --max-time 20 --retry 3 --retry-delay 2 "$U/_zab/update/status.json") || STATUS=
  ENDED='"phase": "(ready|done|refused|interrupted|rolled back: [^"]*)"'
  [[ $STATUS =~ $ENDED ]] ||
    stop "$U/_zab/update/status.json says no ready helper: journalctl -u zab-files-update"
  echo "ok: the timer, and $U/_zab/update/status.json: $STATUS$UNREAD"
  # what the helper reads its request from: 404 with none served; anything else is said, since
  # update.toml can't change without SSH once port 22 is closed
  ASKED=$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "$REQUEST_URL") || ASKED=000  # cut: no answer
  case $ASKED in
    404) echo "ok: $REQUEST_URL answers 404: no request served now" ;;
    200) echo "ok: $REQUEST_URL serves a request" ;;
    *) echo "warning: $REQUEST_URL answers ${ASKED:-000}, not 404 (000: no answer: its name, TLS or the network): check REQUEST_URL, and the admin server's console_url and Caddy, before you close port 22" ;;
  esac
  # 8. authorized_keys: the dedicated key alone, which logged this session in (step 2)
  # by grep's own exit: 1 for no line, 2 for a file it can't read, which may print 0 all the same
  HELD=$(grep -c . "$AK") || stop "$AK can't be read, or holds no line: it is as it was"
  if [ "$HELD" != 1 ]; then
    cp -p "$AK" "$AK.before-bootstrap"
    printf '%s\n' "$KEEP" >"$AK.new" && chmod 0600 "$AK.new" && mv -f "$AK.new" "$AK"
  fi
  LAST=$(ssh-keygen -lf "$AK" | cut -d' ' -f2) && [ "$LAST" = "$DEDICATED_FP" ] || stop "$AK: not the dedicated key alone"
  echo "ok: authorized_keys holds the dedicated key alone"
  if [ -n "$FIRST" ]; then  # the first install pushed with it: nothing to add on GitHub
    echo "ok: the selftest's deploy key pushes to $SCRATCH already"
  else
    pubkey
    echo "the selftest's deploy key, for $SCRATCH's deploy keys, with write access, unless it is there already:"
    echo "$PUB"
  fi
)
```

On a host that has the helper, it prints these lines. `Created symlink …` is systemctl's own,
at the timer's first enable alone; a paste after the first says `already` of Caddy, unless a
paste before it was cut between Caddy's new file and its check (`Caddyfile.restart-pending`,
above). A paste while systemd itself re-executes, as an unattended upgrade may make it just
after a boot, may also print systemctl's own `Failed to get properties: Message recipient
disconnected from message bus without replying`, from any of the block's `systemctl show`
reads (#1305's trials), and each read then goes on as the block has it. In the wait for a run
of the helper's, the read counts as failed, so the wait goes on, as at any read that fails. The
read after `first.py` only leaves needrestart's drop-in as it is, which step 5, or a later
paste, settles. The others stop the paste, each with its own line (#1369): step 1's,
`systemctl can't say whether a first install is at work: nothing was changed; paste again`;
the timer's before step 3, `systemctl can't say whether the helper's timer is enabled, or runs:
nothing from step 3 on was changed; paste again`; step 7's, `systemctl can't name
zab-files-update.service's last run: paste again`, or, after a run of the helper's that
failed, `zab-files-update.service failed, and not for its request's URL: journalctl -u
zab-files-update`:

```text
ok: the values, and the running release has the helper
ok: this session's key is the dedicated key, SHA256:…
ok: zab-files-selftest and its key
ok: update.toml and allowed_signers
ok: the units, and zab-files.service is the release's privileged copy
ok: Caddy runs the release's Caddyfile, and serves files.css
Created symlink /etc/systemd/system/timers.target.wants/zab-files-update.timer → …
ok: the timer, and https://<host>/_zab/update/status.json: {"version": 1, "running": {"release": "v…", …}, "plan": "", "phase": "ready", …}
ok: https://<admin server>/_zab/files-host/request.json answers 404: no request served now
ok: authorized_keys holds the dedicated key alone
the selftest's deploy key, for <scratch>'s deploy keys, with write access, unless it is there already:
ssh-ed25519 AAAA… zab-files-selftest@<host>
```

The paste stays in the login's shell history (`~ubuntu/.bash_history`), as any command typed
there: nothing in it is secret. Its values are names and public keys, and `ALLOWED` is
SECURITY.md's line.

**A host without the helper** gets `RELEASE` first, in the same block, in two pastes:
- **Before anything changes,** the block fetches that one tag from `PUBLIC_REPO`, anonymously,
  as `ubuntu`, into a temporary directory, and verifies it with git: an annotated tag, signed
  by `ALLOWED`'s key, whose own name is `RELEASE`, of `RELEASE_KIND`, with that version in its
  `pyproject.toml`, and with a first install of its own (`first.py`), which the releases
  before 0.2.24 lack. Then it takes that release's helper into the same directory and asks its
  `first.py`, still as `ubuntu`, whether its install runs in a unit of its own (`--unit`),
  which a candidate of 0.2.24 from before #1148 doesn't, and whether what runs is a release a
  first install takes (`--floor`): the helper's own comparison, by which a candidate of 0.2.18
  comes before 0.2.18.
  A release that its `src/zab/__init__.py` doesn't name, or whose file `ubuntu` can't read, is
  none it takes. With no `/opt/zab-files` at all, which only a first install cut between its
  switch's renames leaves (with no mark, the block stops before), it is root's `first.py` that
  answers, after it has put the release back. Anything else is a `stopped: …`, with nothing
  changed.
- **`python3-venv`,** which the install's venv needs: where it is missing, the block installs it
  then, as root, with apt-get, by the update by hand's step 2's own command, and says `ok:
  python3-venv, installed with apt-get` after apt's own lines: that the package is installed
  now, and not where it came from (the host's sources, or a package left unpacked on the host,
  which apt only configures), which nothing checks. needrestart restarts nothing: `zab-files`
  keeps running on what it loaded, even if apt upgrades `python3.12` with it. apt removes no
  package (`--no-remove` stops it first) and keeps a configuration file changed on the host
  (`--force-confold`), as step 2 does. A host that has it, as one updated by hand has, prints
  nothing for it.
- **The selftest's deploy key, once.** After steps 3 and 4, the block takes that release's
  helper alone from the verified tag into a directory of this paste's own under
  `/var/lib/zab-files-update/first-install`, root's, and runs its `first.py` as root. While the
  key step 3 made can't push to `SCRATCH`, that tries nothing, and the first paste ends with
  the key: the public half that the selftest's own user derives from its private key, which is
  the one its ssh offers, whatever an `id_ed25519.pub` beside it holds. Add it on GitHub, to
  `SCRATCH`'s deploy keys (the repository's Settings, Deploy keys), **with write access**; then
  paste the block again, whole.
- **The second paste installs the release,** as an in-band update does, with the helper's own
  code, and under the same limits: `first.py` runs it in a unit of its own,
  `zab-files-first-install.service`, with every setting of the release's
  `zab-files-update.service` but its command, and prints its lines from the journal as they
  come. It fetches and verifies the tag again (it must be the tag the block verified), stages
  it in `/opt/zab-files.new`, builds its venv from the hash-pinned `requirements.txt`, and runs
  every staged check: the import and render check, the staged server on port 8081, the
  selftest, the gone check and a share's round trip. Then it switches, with one restart (Caddy
  answers 502 for a second or two), checks the switched server (the unit, `files.css`, the
  journal, the selftest against `https://<host>`), and rolls back by itself if one of those
  fails. It prints each phase. About 7 minutes on a small host with two mirrors: under a minute
  to the switch, then 5½ minutes' wait for the new release's first gone check, whose line it
  prints (step 7 of *Updating a running server* reads it), and its checks. Longer where PyPI
  or GitHub answer slowly.
  Then the block goes on with steps 5 to 8, as on a host that had the helper.
- **What ran before** stays in `/opt/zab-files.old`, with its unit, until the next update. The
  release before that one, if an earlier update left it there, is removed at the switch.
- **A failure leaves what ran serving, unless the rollback itself fails.** A staged check
  that fails changes nothing of the running service; a check that fails after the switch puts
  the release before back, with its unit, and restarts it. If that release then doesn't
  restart, or doesn't pass its checks, the end is `broken`, and the host may not be serving:
  **`broken`**, below, says what the next paste puts right by itself, and what is left to
  repair by hand.
- **A lost connection ends no install, nor does Ctrl-C.** The install's unit is systemd's,
  outside your session: a lost connection, or Ctrl-C, ends the block and the printing of the
  install's lines, never the install, which goes on to its end by itself, switched and
  checked, or rolled back. None of the block's steps after `first.py` runs. Log in again.
  While the install still runs, a paste stops at its step 1 with `stopped: a first install is
  at work on this host …`, and changes nothing; the command that line names follows the
  install's lines. Once it has ended (an install takes about 7 minutes), paste again.
  If it ended well, the paste's first line says `a first install before this one didn't
  end`, and `first.py` says `runs already`, after it has asked the service and the key again;
  the block goes on with steps 5 to 8. If it was refused, or rolled back, the paste's first line
  says `the running release has no update helper`, and the install starts over. apt, where the
  block installs `python3-venv`, runs in your session: a connection lost there, or Ctrl-C, may
  leave dpkg interrupted, which `sudo dpkg --configure -a` repairs; then paste again.
- **An install cut** (its unit stopped, or its `first.py` killed) is put right by the next
  paste. Before anything else it undoes a switch that was cut before its checks passed, and
  says so; then it starts over. Cut after them, in the last wait, the release stays, and the
  block goes on. That paste, as every paste on a host without the helper, fetches and verifies
  the tag from GitHub before it runs anything: while GitHub can't be reached from the host, it
  stops at the fetch with nothing changed, and the host stays as the cut left it until a paste
  gets through. **Don't cut it at `switching`,** and paste again at once if it was: nothing
  puts a cut switch right before the next paste, since the host has no timer yet, and until
  then `zab-files` may run the new release unchecked, or not at all.

```text
ok: the values, and the running release has no update helper: v… is installed first
ok: this session's key is the dedicated key, SHA256:…
ok: v… is tag <its ID> of commit <its ID>, signed by ALLOWED's key
ok: zab-files-selftest and its key
ok: update.toml and allowed_signers
zab-files-update: first install: the selftest's key can't push to <org>/<scratch> yet: …
the selftest's deploy key, for <scratch>'s deploy keys, with write access:
ssh-ed25519 AAAA… zab-files-selftest@<host>
stopped: that key can't push to <scratch> yet: add it on GitHub (…), then paste again
```

The second paste prints the first paste's lines up to `ok: update.toml and allowed_signers`
again, five, but not `ok: python3-venv, …`, which only a paste that installed it prints; then:

```text
zab-files-update: first install: staging
zab-files-update: first install: testing the staged release
zab-files-update: first install: switching
zab-files-update: first install: checked; the first checks pending
zab-files-update: first install: switched and checked
zab-files-update: first install: first check: gone check: <n> mirrors, <n> exist, 0 not found, 0 unknown; removed none
zab-files-update: first install: first check: share check: <n> repositories with shares; revoked 0
ok: v… runs, installed by its own helper
ok: the units, and zab-files.service is the release's privileged copy
ok: Caddy runs the release's Caddyfile, and serves files.css
Created symlink /etc/systemd/system/timers.target.wants/zab-files-update.timer → …
ok: the timer, and https://<host>/_zab/update/status.json: {"version": 1, "running": {"release": "v…", "commit": "…", "files_tree": "…"}, "plan": "", "phase": "done", …}
ok: https://<admin server>/_zab/files-host/request.json answers 404: no request served now
ok: authorized_keys holds the dedicated key alone
ok: the selftest's deploy key pushes to <scratch> already
```

Its status says `"plan": "", "phase": "done"`, with the release, its commit and its
`files_tree`. Its last line says that nothing is left to add on GitHub. `Created symlink …` is
systemctl's own, at the timer's first enable alone.

- **`stopped: python3-venv isn't installed, and apt-get couldn't install it …`**: apt's lines
  above it say why. `apt-get update` stops at once while another apt holds the lists' lock; the
  install waits up to 300 s for dpkg's. Or a source out of reach, a full disk. The first
  install hasn't started, and nothing else changed but what apt did: paste again once it works.
  Where apt says `Packages need to be removed but remove is disabled.`, it installed nothing,
  since the install would have removed a package (`--no-remove`): stop, and open an issue with
  apt's lines.
  **`… though apt-get ended well`**: `dpkg-query -W python3-venv` says what is there; stop, and
  open an issue with it.
- **`stopped: the fetch of … failed, or took over 300 s`**, **`… a lightweight tag …`**,
  **`… not signed by ALLOWED's key`**, **`… a renamed ref is refused`**, **`… another
  version`**: the tag is not the signed release `RELEASE` names, or the fetch didn't end in
  time. Nothing was changed: check `RELEASE` and `PUBLIC_REPO`, then paste again.
- **`first install: v… runs, a release before v0.2.18 …`** or **`first install:
  /opt/zab-files/src/zab/__init__.py names no release`**, then **`stopped: no first install of
  v… is made here, as the line above says: nothing was changed`**: the release that runs is
  none a first install takes: one before 0.2.18 (a candidate of 0.2.18, `0.2.18rc1`, is before
  0.2.18), or one that file doesn't name, or whose file `ubuntu` can't read. That host is
  updated by hand first (*Updating a running server*, above).
- **`stopped: … has no first install (…)`**: `RELEASE` names a release before 0.2.24, the
  first that installs itself, as an admin server not yet upgraded names by `!version`. Nothing
  was changed. Upgrade the admin server first, then paste again with the release it runs.
- **`stopped: …'s first install doesn't run in a unit of its own …`**: `RELEASE` names a
  candidate of 0.2.24 from before #1148, whose `first.py` would install in this session,
  outside the update unit's limits. Nothing was changed: name a later one.
- **`stopped: …'s first install can't be taken: …`**: that release's helper couldn't be taken
  from its tag (its archive or its extraction failed: the lines above say why, a full disk,
  say), or it is not one to run (a link in it), or it couldn't be looked through. Nothing of it
  was run as root, and what ran serves. Paste again once what the lines above name is put
  right; if it says the same, stop, and open an issue.
- **`stopped: ALLOWED is not one signer's line, and no more: …`**, **`… not SECURITY.md's
  line`**: `ALLOWED` is not the line the block came with: one line, the maintainer's of
  SECURITY.md. Nothing was changed. Take the block afresh, and paste again.
- **`stopped: zab-files-selftest can't derive the selftest's public key …`**: the key's own
  user can't load `/etc/zab-files/selftest/id_ed25519`, and ssh-keygen's line above the stop
  says why (its owner, its mode, a passphrase, a file that is no key). No key to add was
  printed, since none would be the one its ssh offers. The block made that key, as that user,
  with no passphrase: one that doesn't load was changed since.
- **`zab-files-update: first install: …`, then `stopped: the first install of v… stopped with
  exit …`**: `first.py`'s line says why, and no step after it was run. Paste again once what
  the line names is put right, or has ended. Where that line is `… the journal couldn't be
  read to the install's end: …`, it is the launcher's: the install's last lines are in the
  journal it names, and the last of them is the line to read here.
  - **A line that ends `nothing was started`:** this paste started no unit, and changed
    nothing of what serves, which is what the paste before left: the release before, or the
    new one after an install whose connection was lost, or a switch that install's cut left
    for the next run to put right. Put right what the line names (`systemd-tmpfiles`'s words,
    the journal), then paste again.
  - **The release before still serves after these lines alone:** a refusal before the staging
    (`/etc/zab-files/zab-files.env names no organization`, §3; the floor), but for another
    run's lock (below); a staged check that failed; `rolled back: <check>`; and, at the paste
    of the first install, a refusal of the tag, or `the selftest's key couldn't be tried on
    <org>/<scratch>: …`, whose words, git's own, say why: a key GitHub knows and gives no
    write access (one added without *Allow write access*), a scratch repository that isn't
    there, GitHub out of reach.
  - **After any other line, the new release may be in place, or on its way,** and the line
    says what `first.py` knows:
    - `another run of the helper holds its lock`: a run at work, which may have switched.
      Wait for it to end (about 7 minutes), then paste again. This paste ran steps 3 and 4
      again before it;
    - `first install: systemd-run: …`, `its unit ended otherwise …` (a kill, a stop, a command
      it couldn't start: the journal command it names says which), `systemd-run ended …`
      (before its unit), `its unit's record can't be read …`, or `interrupted: …` (Ctrl-C):
      the install's unit may have run, and may be at work still. Paste again: its step 1 says
      whether it is, and once it has ended, the paste puts a cut switch right;
    - `v… runs here, but not as its helper installs it`: a tree of that version that isn't
      recorded as this helper records a release it installs (no helper there, or a `REVISION`
      or `FILES_TREE` that isn't the tag's), refused at every paste, with nothing changed;
      *After an update by hand*, below, is for a maintainer who put it there;
    - `v… is installed here, but zab-files doesn't pass its checks`: the release is in place,
      and its service is down, as after a boot at which it failed to start; the line names the
      two commands;
    - `the selftest's key couldn't be tried on …` at a paste after the install: the release is
      in place, and serves, and the key's check failed as above;
    - a file's error, or `internal error`, after the switch; and `broken` (below).
- **`stopped: this host has the update helper's units already, and /opt/zab-files holds no
  helper now …`**: a host that was bootstrapped, caught while an update of the helper's own is
  between its two renames, under way or cut. Nothing was changed, and no first install is made
  there: the helper's next run puts the release back, within a minute by its timer where one
  runs. Where `systemctl is-active zab-files-update.timer` says anything but `active`, no timer
  starts it, as after a first paste cut in its step 7 before the timer was started (a power
  loss, say): start that run as the line says (*The timer, after a cut*, below; #1369). Paste
  again after it.
- **`stopped: /opt/zab-files is no directory …`**: the same, on a host that was never
  bootstrapped: an update by hand between its renames. Finish it, or put the release back
  (*Rollback*, above: its last paragraph), then paste again. Nothing was changed.
- **`stopped: no answer to … (it failed, or sudo did)`**: the block asked root whether
  something is there, or as the release has it, and got neither a yes nor a no. It did nothing
  on a guess, and nothing after that step changed: paste again.
- **`stopped: another paste of this block is at work on this host …`**: the block holds a lock
  of its own from its first line to its last, so a second paste, from another login, never
  runs beside it. Nothing was changed. Wait for the other one to end, then paste again. Where
  no other paste is at work, a paste ended with Ctrl-C may have left its shell running, rarely:
  bash 5.2 hangs when the Ctrl-C lands in the few instructions where it starts waiting for a
  command it just started (#1388; BOOTSTRAP's *A `deploy.sh` that doesn't end after a Ctrl-C*).
  That shell keeps the lock, uses a whole CPU, and only SIGKILL ends it. `ps -o
  pid,pcpu,etime,args -u ubuntu` lists it, a `-bash` (a pasted block's subshell) whose `%CPU`
  climbs toward 100 from one listing to the next; `kill -9 <that PID>`, then paste again.
- **`stopped: a first install is at work on this host …`**: a paste whose connection was lost,
  or that was ended with Ctrl-C, started that install, which goes on by itself in its unit
  (*A lost connection ends no install*, above). Nothing was changed. Follow it with the
  command the line names, and paste again once it has ended.
- **`stopped: systemctl can't say whether a first install is at work`**: nothing was changed;
  paste again.
- **`stopped: this session logged in with …`**: log out, log in afresh as `ubuntu` with
  `-o IdentitiesOnly=yes -i ~/.ssh/zab-deployer`, and paste again. Nothing was changed.
- **`stopped: Caddy didn't serve files.css …`**: the old Caddyfile is back, and Caddy restarted
  with it. Nothing after step 6 changed. `Caddyfile.restart-pending` stays: the next paste
  installs the release's file again, restarts Caddy and checks it. Where the old one couldn't be
  put back (`… can't be put back: sudo cp -p …`), the release's file stays with its mark, and the
  next paste restarts Caddy with it and checks it again, whether or not that `cp` ran.
- **`stopped: Caddy runs the release's Caddyfile already, but … doesn't answer`**: on a paste
  after the first, the Caddyfile is the release's, and `zab-files` or Caddy is down. The line
  names the commands that say which, and why. Nothing after step 5 changed: paste again once
  `files.css` answers.
- **`stopped: zab-files-update.service failed, and not for its request's URL`**: the helper's
  run failed otherwise (a request refused, another run holding its lock, a helper that can't
  start), or the block can't find this step's own run (its systemd invocation), so the status,
  whatever it says, may be a run before's. The timer runs again. `sudo journalctl -u
  zab-files-update -n 30` says why; paste again once it is put right. Nothing after step 7
  changed.
- **`stopped: a run of zab-files-update.service is still under way after a minute`**: a run
  of the helper's, an update, say, which takes about 7 minutes. Before step 3, with nothing
  from step 3 on changed, the timer is as it was when the paste began: running again if it
  ran, stopped if it was stopped. At step 7, the clean-up enables and starts it. Paste again in
  a few minutes: a paste while that run goes on stops here again, and changes nothing more.
- **`warning: <REQUEST_URL> answers …`**: the helper can't read its requests there, so no
  `!upgrade-files` would reach it. Find out why before you close port 22: a mistyped
  `REQUEST_URL` (paste the block again with the right one: step 4 rewrites `update.toml`), or
  an admin server whose Caddy isn't serving yet (no `console_url`, ADMIN §4.3).
- **Any other `stopped: …`** names what failed. The steps before it are done; paste again once
  it is fixed.

**The timer, after a cut** (#1138). The block stops the helper's timer before its own run of the
helper (before step 3 on a host bootstrapped already, at step 7 otherwise), and enables and
starts it right after that run, at step 7 (`enable --now`). In between, every way out of the
block puts it back, a `stopped:`, a lost connection and Ctrl-C included: the block's clean-up
does, as its shell exits. From step 7 on it enables and starts it. Before step 7 it starts
again a timer that was running when the paste began, enabled or not as it was (one that ran
though disabled, as a hand route's `disable --now` cut midway leaves it, stays disabled), and
leaves stopped one that was stopped, until a paste reaches step 7. Only a cut in between that no clean-up
runs after (a `kill -9` of the block's shell, the host's power lost), or a sudo that fails inside
the clean-up, leaves the timer stopped. A stopped timer starts no run of the helper, so an
`!upgrade-files` approved meanwhile isn't read until it runs again; a run already started, step
7's own, goes on to its end while the host stays up. The timer is still enabled then where a
paste before enabled it, and a reboot starts it; on a first paste it was never enabled. A paste
of the block again puts both right, at its step 7. One cut it doesn't: a power loss in the
middle of step 7's own run, where that run was an update (a request approved meanwhile). Its
switch or its rollback may be left half done, which the helper's next run puts right before
anything else, and on a first paste no timer starts that run after the boot. A paste before it
stops short of step 7: at step 1 (`stopped: this host has the update helper's units already,
and /opt/zab-files holds no helper now …`), between the switch's renames, or at step 6
(`stopped: Caddy runs the release's Caddyfile already, but … doesn't answer`), where the new
release didn't start. So after a power loss during step 7, start that run first, in A, with the
command step 1's line names, then paste again:

```bash
sudo systemctl start zab-files-update.service; systemctl show -p ActiveState --value zab-files-update.service
# inactive
# or, where that run failed, systemd's own two lines first, then failed:
# Job for zab-files-update.service failed because the control process exited with error code.
# See "systemctl status zab-files-update.service" and "journalctl -xeu zab-files-update.service" for details.
# failed
```

At `failed`, `sudo journalctl -u zab-files-update -n 30 --no-pager` says why.

At `failed`, the helper's status says whether that run could put the release right:

```bash
sudo grep -o '"phase": "[^"]*"' /var/lib/zab-files-update/status/status.json
# "phase": "broken", or another phase
```

At `"phase": "broken"` (a rollback that couldn't put the release before back, or `the rollback
failed …`), a paste can't finish either: it stops at step 6 while the release doesn't serve.
The helper tries its rollback three times in all, one try a run, and on a first paste no timer
starts those runs. Start each yourself, in A, and read its lines, its phase, and the helper's
markers before the run and after it: `switch-pending`, and `rollback-pending`, whose
`"attempts"` is the count of tries. Start the next while that count rises, and once more after
a run that counted none (#1295): stop once a run leaves the markers as it found them and says
what the run before it said. A line that counts no try comes back the same at every run, which
never reaches `the rollback failed 3 times`. The block reads the run's lines by its unit and the
moment it started, to the microsecond, not by its `InvocationID`: with the timer off, as on a
first paste, systemd forgets that of a run that ended well, and a read by it finds nothing
(#1376).

```bash
sudo grep -H . /var/lib/zab-files-update/switch-pending /var/lib/zab-files-update/rollback-pending
SINCE=$(date -u '+%Y-%m-%d %H:%M:%S.%6N UTC'); sudo systemctl start zab-files-update.service
sudo journalctl -u zab-files-update --since "$SINCE" -o cat --no-pager | grep '^zab-files-update: '
sudo grep -o '"phase": "[^"]*"' /var/lib/zab-files-update/status/status.json
sudo grep -H . /var/lib/zab-files-update/switch-pending /var/lib/zab-files-update/rollback-pending
# /var/lib/zab-files-update/switch-pending:{"version": 1, "step": "renames"}
# /var/lib/zab-files-update/rollback-pending:{"version": 1, "check": "<check>", "attempts": 1}
# zab-files-update: <plan>: a rollback cut before it was done was finished
# "phase": "rolled back: <check>"
# grep: /var/lib/zab-files-update/switch-pending: No such file or directory
# grep: /var/lib/zab-files-update/rollback-pending: No such file or directory
```

- **That, or another phase than `broken`:** the release before is back, and serves. Paste
  again. At `"phase": "rolled back: cut"`, whatever lines the journal showed, a helper from
  before #1376, such as 0.2.25's, may have left `zab-files` down. Some of its runs that put a
  cut switch's or rollback's release back start or restart `zab-files` without asking it to
  answer, so one that exits at once (78) stays down (#1376); and before #1336, its run after
  one that put a cut switch back and failed to sync it (#1305's Codex) starts nothing, so a
  `zab-files` down and not retrying then (one that exited 78, or was stopped) stays down. One
  that only found no release at a boot comes back by itself: its unit retries every 5 seconds
  (#1363's review). A later helper that puts a release back itself starts it, or restarts it, and
  has it answer, or says `broken`; at this phase, no later run checks a service that an earlier
  helper left down (#1441). So first, whichever release runs, `sudo systemctl start zab-files &&
  sleep 5 && systemctl is-active zab-files`, which must say `active`; it leaves a running one as
  it is.
- **`zab-files-update: the rollback failed 3 times: left for break-glass SSH`:** no try is left.
  **`broken`**'s *By hand, after `the rollback failed 3 times` alone* (below), not its "Paste
  again first"; then paste again.
- **`"phase": "broken"`, its count one more after the run than before it** (no `rollback-pending`
  before it counts as 0), after systemd's own `Job for zab-files-update.service failed …` and a
  line such as `zab-files-update: the rollback failed: …` or `… the release put back didn't
  restart`: that try failed, and counted. This block again, for the next; unless that line
  names the disk's own error (`No space left on device`, `Read-only file system`). Then the
  helper could write the count, and a write after it failed: the rollback's rename in `/opt`,
  its unit in `/etc/systemd/system`, or the removal of its markers in
  `/var/lib/zab-files-update` (#1305's Codex), as the line names it where it can. Each try
  spends one of the three until that disk is put right. **`broken`**'s *Paste again first*, its
  bullet on a try's count (below), and run the block no more until the disk is put right.
- **`"phase": "broken"`, and no count rose:** that run counted no try. This block once more,
  unless that run left the markers as it found them and said what the run before it said: a run
  that counts nothing either puts right what the one before left, or says the same again
  (#1305's Codex). The one before may have made a step and then failed to sync its directory
  (`zab-files-update: OSError: …`): a cut switch put back, whose marker the next run removes
  once `zab-files` answers (where it doesn't, that run says the service's own line, and the
  run after it the same, which this list's first entry below takes), or a marker removed, after
  which the next run checks the service and says `ready` (`… the directories are whole, and
  zab-files passed its checks`); or a rollback may have written its first count, 0, and then
  failed to write the next. Once a run says the same again, run the
  block no more, and go by its line:
  - about the service alone (`zab-files-update: the release before is back in place, but
    zab-files doesn't start`, `the unit: not active`, `files.css: no answer`, `the journal:
    …`): no rollback is pending. **`broken`**'s *A line about the service alone* (below) puts
    the service right; then paste again.
  - with the disk's own error (`No space left on device`, `Read-only file system`): a disk
    refused that run before any count. That is `/var`'s, where the count itself couldn't be
    written, or another, as `/opt`'s refuses a switch's rename put back (`OSError: …
    '/opt/zab-files.old' -> '/opt/zab-files'`, #1305's Codex); the line names the file where
    it can. **`broken`**'s *Paste again first*, its bullet on a try's count (below), whose
    checks cover `/var`, `/opt` and `/etc`, and run the block no more until the disk is put
    right.
  - any other, such as `… is of version …, not 1`, `… don't say which of its steps it made`,
    `… is missing, and no cut switch or rollback explains it` or `… has no saved unit: nothing
    to roll back to`: **`broken`**'s *Anything else: stop, and change nothing* (below).

At another phase than `broken` after the first run's `failed`, its journal's lines say why it
failed. Where they say `zab-files-update: the request's URL …` alone (the admin server offline,
which step 7 takes as it is), or `zab-files-update: another run of the helper holds its lock`
(which the paste waits for), nothing is to be put right: paste again. Otherwise put right what
they name, then paste again.

For the timer alone, instead of a paste again, in A: this asks systemd, starts the timer where
it is enabled and stopped, and says any other answer as it is:

```bash
TIMER="$(systemctl is-enabled zab-files-update.timer 2>&1):$(systemctl is-active zab-files-update.timer 2>&1)"
case $TIMER in
  enabled:active) echo "the timer runs" ;;
  enabled:inactive | enabled:failed) sudo systemctl start zab-files-update.timer && systemctl is-active zab-files-update.timer ;;
  disabled:inactive | not-found:inactive) echo "the timer isn't enabled: paste the block again" ;;
  *) echo "stopped: systemd says $TIMER (is-enabled:is-active): nothing was started" ;;
esac
# the timer runs    (or: active, where it has just started it)
```

At `stopped:`, systemd's own words say why it couldn't answer (a `Failed to connect to bus`, say);
nothing was changed. Find out why before anything else.

Where step 7 ends with systemctl's own line, `Failed to enable …`, and no `ok: the timer, …`
after it, the timer may be stopped as well: put right what systemctl's line names, then paste
again.

**`broken`.** The helper couldn't put the release before back, or put it back and found its
service not answering (#1376), or couldn't tell where a switch stopped. `first.py`'s line says
which, a second one names this paragraph, and the status says `broken`. `zab-files` may not be
serving.

**Paste again first.** At its next run the helper puts right what it can, before anything
else, and nothing of this is done by hand:
- a switch stopped at one of its renames (`…: the next run puts it back`) is undone, and a
  rollback that couldn't start (`the rollback couldn't start: …`) is made;
- a rollback that didn't end is made again from where it stopped, whatever stopped it: a
  rename, the saved unit, the restart, a check of the release put back (`the rollback failed:
  …`, `the release put back didn't restart`). It gets three tries in all, the first in the run
  that began it. The paste after the third changes nothing, and says `the rollback failed 3
  times: left for break-glass SSH`.
- a try counts only once the helper has written its count, before it moves anything:
  `sudo cat /var/lib/zab-files-update/rollback-pending; echo` shows it, `"attempts": n`. Where
  `/var` is on a full or read-only disk, that write fails, so the tries never reach the third:
  every paste, and every run of the helper's timer, fails again. The sign is the disk's own
  error, `No space left on device` or `Read-only file system`, with the same `attempts` after
  each paste, wherever the error shows:
  - in two pastes' same `the rollback failed: …`;
  - in a paste that ends before that line, at an earlier step that writes to the same disk,
    with or without a `stopped:` after the error;
  - on a host that has the helper, in the journal of its run at step 7, whose paste ends with
    `stopped: zab-files-update.service failed, and not for its request's URL`: `sudo journalctl
    -u zab-files-update -n 30 --no-pager` shows the error, in `the rollback failed: …` or in
    another line, such as one naming the helper's lock (`/var/lib/zab-files-update/lock`),
    which a read-only disk refuses before the rollback is reached.

  Where that `sudo cat` says `No such file or directory`, there is no count: the rollback
  couldn't start at all (`the rollback couldn't start: OSError`), and the disk's error shows
  at the next paste, whose run tries that rollback again. The same line with the marker there
  is a cleanup that failed after it, which the count shows as any other try. With no rollback
  begun, a switch cut between its renames is put back by a rename in `/opt`, which a read-only
  `/opt` refuses (`OSError: … '/opt/zab-files.old' -> '/opt/zab-files'`), with no count either.

  Where `/opt` or `/etc` is on another filesystem than `/var`, and that one is full or
  read-only, the count is written, and then the rollback's rename in `/opt` or its unit in
  `/etc/systemd/system` fails (#1295): at each paste whose run of the helper reaches the
  rollback, the same `the rollback failed: …` with the disk's error, but `attempts` one more
  each time, until `the rollback failed 3 times`. Each such paste spends a try. A paste that
  stops before that run, at a step of its own that writes to `/etc` (`/etc/zab-files`, at its
  steps 3 and 4), shows the disk's error there with the count unchanged, as above (#1305's
  Codex).

  Then paste no more. `df -h /var/lib/zab-files-update /opt /etc/systemd/system` shows a full
  disk, `df -i /var/lib/zab-files-update /opt /etc/systemd/system` one out of inodes (`IUse%`
  at 100%, which gives `No space left on device` too, with space left), and `for d in
  /var/lib/zab-files-update /opt /etc/systemd/system; do findmnt -no TARGET,OPTIONS -T "$d";
  done` a read-only one (`ro,…`). Put that right first, then paste again: the tries count from
  there, while any are left; after `the rollback failed 3 times`, *By hand, after `the rollback
  failed 3 times` alone* (below). On a first paste, whose timer was never enabled, which run
  of the helper met the disk says what comes next, once the disk is put right:
  - **`first.py`'s, before step 5** (`sudo ls /var/lib/zab-files-update` lists
    `first-install`, the first install's mark): just paste again. The mark sends that paste
    through `first.py` again, whatever `/opt/zab-files` holds, and `first.py` puts right what
    the disk refused before anything else. The helper's units aren't installed yet, so there
    is no `zab-files-update.service` to start (`Unit zab-files-update.service not found`).
  - **step 7's** (no `first-install` there): go back to *The timer, after a cut*'s block
    instead, and paste again once a run of it leaves another phase than `broken`. Only a run of
    the helper puts back what the disk refused. A paste before that run stops at step 1 (`…
    /opt/zab-files holds no helper now …`, with the command that starts it) only where
    `/opt/zab-files` itself is missing, a switch cut between its renames. Where the release is
    back in `/opt` and only the saved unit in `/etc/systemd/system` was refused, or where the
    rollback's first rename was refused, so that `/opt/zab-files` still holds the release that
    failed, its helper whole (#1369), the paste goes on, and may stop later, at step 6 say, with
    no word of that run: start the run first either way.

**A line about the service alone, at a paste again** (`the release before is back in place,
but zab-files doesn't start`, `the unit: not active`, `files.css: no answer`, `the journal:
…`), with no `rollback-pending` in `sudo ls /var/lib/zab-files-update`, and a `switch-pending`
there only beside `/opt/zab-files` and `/opt/zab-files.new` with no `/opt/zab-files.old` (`ls -d
/opt/zab-files*`): a switch cut before its renames, or put back (#1376), its release in place,
whose service hasn't answered yet, and whose marker the next run removes once it does (#1363's
Codex). Then the directories are whole, and nothing is moved or removed. `sudo journalctl -u
zab-files -n 30 --no-pager` says why the service doesn't run (the token, the organization's
file, the venv). Put that right, `sudo systemctl restart zab-files`, and paste again.

**By hand, after `the rollback failed 3 times` alone,** and only in one of the two states
below. In A:

```bash
ls -d /opt/zab-files*
sudo cat /var/lib/zab-files-update/rollback-pending; echo
# {"version": 1, "check": "…", "attempts": 3}
```

- **`/opt/zab-files` and `/opt/zab-files.failed`, and no other,** and
  `sudo test -f /opt/zab-files/zab-files.service.installed && echo yes` says `yes`: the
  rollback made its renames. The release before is back in `/opt/zab-files`, `.failed` holds
  the release that failed, and what is missing is the service. Nothing is moved or deleted: go
  on with *The release's own unit*, below.
- **`/opt/zab-files` and `/opt/zab-files.old`, and no other;**
  `sudo test -f /opt/zab-files.old/zab-files.service.installed && echo yes` says `yes`; and
  `sudo cat /opt/zab-files/REVISION` prints the commit of the release that failed: the
  rollback never made its first rename. Which release failed, the status says (`sudo grep -o
  '"plan": "[^"]*"' /var/lib/zab-files-update/status/status.json`): at `"plan": ""`, a first
  install, whose commit is this paste's line `ok: v… is tag … of commit …`; at `"plan":
  "P-n"`, the update that `!upgrade-files` plan approved, at step 7 or a run of the timer,
  whose commit is in that plan's line `the admin server runs v…: commit …`, in its plan
  message (a paste on a host that has the helper prints no `ok: v… is tag` line).
  `/opt/zab-files` holds the release that
  failed, and `.old` the one before. Put right what stopped the rename, which the tries' own
  lines named (`the rollback failed: …`: a full or read-only disk); then *Rollback*'s first
  chain (above), which makes both renames, installs the saved unit and restarts; then *The
  checks*, below.
- **Anything else: stop, and change nothing.** Another line that a paste again repeats (`… is
  of version …, not 1`, a marker this release doesn't read; `… don't say which of its steps it
  made`; `… is missing, and no cut switch or rollback explains it`; `… has no saved unit:
  nothing to roll back to`), other directories than these, a marker that isn't as shown,
  another `REVISION`: move and delete nothing, remove no marker, and open an issue with
  `first.py`'s lines and what `ls -d /opt/zab-files*` and `sudo ls /var/lib/zab-files-update`
  print. `/opt/zab-files` may hold a release that works, with an older one beside it in
  `.old`: a rename on a guess would put the older one over it. One of these states is
  `/opt/zab-files.failed` and `/opt/zab-files.old` with no `/opt/zab-files` (the rollback's
  second rename failed at each of its tries), which `ls -d /opt/zab-files*` shows: nothing
  serves there, since the live path is missing. It too is left as it is, for the issue.

**The release's own unit,** then its service:

```bash
sudo cmp /opt/zab-files/zab-files.service.installed /etc/systemd/system/zab-files.service && echo "its own unit" &&
  sudo systemctl daemon-reload && sudo systemctl restart zab-files && sleep 5 && systemctl is-active zab-files
# its own unit
# active
```

The restart comes only after `its own unit`: never under another release's unit.
- **No `its own unit`** (`cmp` says where the files differ, or that one is missing, and
  nothing is restarted):
  `sudo install -m 0644 /opt/zab-files/zab-files.service.installed /etc/systemd/system/zab-files.service`,
  then the chain again.
- **Not `active`:** `sudo journalctl -u zab-files -n 30 --no-pager` says why (the token, the
  organization's file, the venv). Put it right, then the chain again.

**The checks,** as the helper makes them of a release it put back: `files.css` on the service's
own port, and the log of the service's current start alone, since an earlier start's lines
prove nothing of this one:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/_zab/static/files.css
# 200
sudo journalctl "_SYSTEMD_INVOCATION_ID=$(systemctl show -p InvocationID --value zab-files)" -o cat --no-pager |
  grep -e 'serving the repositories' -e 'rendering off' -e Traceback
# serving the repositories of <org>      (that line alone)
```

**Only when both are exactly as shown,** the helper's two markers, which are what stops every
paste, in the order the helper's own rollback removes them, the second only once the first is
gone: cut between the two, or with the first one's removal failed, the rollback's marker is
left, and the next paste says `the rollback failed 3 times` of the first state above again.
They are in a block of their own, so that a paste of the checks never reaches them:

```bash
sudo rm -f /var/lib/zab-files-update/switch-pending && sudo rm -f /var/lib/zab-files-update/rollback-pending
sudo ls /var/lib/zab-files-update
# no rollback-pending, and no switch-pending
```

Then paste the bootstrap's block again. With the directories whole and no marker, its first
install checks the service itself, prints `the directories are whole, and zab-files passed its
checks`, and starts over. At `"plan": "P-n"` there is no first install: the release put back
has the helper, so the paste installs nothing, and the helper's next run, at the paste's step 7
or by its timer, finds the same: its status then says `"phase": "ready"`.
That update is not tried again, since the helper acts on a request once (`taken.jsonl`). Find
why it failed first (its plan's result; `sudo journalctl -u zab-files-update -n 50
--no-pager`): a new `!upgrade-files` is a new try of the same release, whose checks must pass,
so it fails the same way until that cause is put right, or shown to have passed (a blip of the
network, say).

**After an update by hand.** `first.py` installs a release, or refuses: it takes for installed
only a tree recorded as it records a release it installs (its helper there, and the tag's
`REVISION` and `FILES_TREE`), and no code decides that one was installed by hand. A
maintainer does, who after a first install that failed chooses *Updating a running server*
(above) for that release, break-glass. **Failed** means exactly this: the last paste ended
with `first.py`'s own line, `zab-files-update: first install: …`, and the block's `stopped: the
first install of … stopped …` under it, and that line of `first.py`'s is neither `another run
of the helper holds its lock`, nor one that ends `nothing was started`, nor one of a unit that
may have run (`systemd-run: …`, `its unit ended otherwise …`, `systemd-run ended …`, `its
unit's record can't be read …`, `interrupted: …`). Those lines, or a paste that stopped with
`another paste of this block is at work` or `a first install is at work`, are an install or a
paste at work, or one that a paste puts right: wait for it to end, put right what the line
names, and paste again. Where `first.py`'s last line is `… the journal couldn't be read to the
install's end: …`, the line meant here is the install's last line in the journal that line
names, not that one.

**First, before anything else:** no install at work, by the helper's own lock, which a first
install holds from its start to its end. On a host without the helper's units nothing else
starts a run of the helper but a paste, so a lock that is free now stays free while no paste
is made:

```bash
sudo flock -n /var/lib/zab-files-update/lock true && echo "no install at work" || echo "stopped: the helper's lock is held, or can't be taken"
# no install at work
```

At `stopped:`, change nothing by hand: an install still at work ends by itself; paste again
after it. (The block below prints `none` where no first install ever began, and this paragraph
is not for that host.)

**Then, in this order, with no paste of the block in between:** the update by hand,
completed, and checked through its step 7; at once after it, whether a request could be
replayed (the question below); then the helper's state moved aside,
under the helper's own lock (the command below), all but the lock and its record of the
requests it took, `taken.jsonl`, which stay where they are, so that it never acts twice on
one; then the block, pasted. The command, cut midway, is run again, and moves the rest.

Whether the helper ever took a request, root's answer:

```bash
sudo sh -c 'if test -s /var/lib/zab-files-update/taken.jsonl; then echo "requests taken"; else echo "none taken"; fi'
```

- `none taken`: no request can be replayed, whether the admin server answers or not. Go on
  with the state's move.
- `requests taken`: first step 8's first block (*Updating a running server*), until it says
  `moved aside`, since a request that a killed apply left served would keep the helper from
  saying `ready` at the block's step 7 (that block's entries say how one goes); then the
  state's move.
- Neither (sudo's own line): nothing was asked. Change nothing, and find out why sudo fails.

The state's move:

```bash
sudo flock -n /var/lib/zab-files-update/lock sh -c 'S=/var/lib/zab-files-update; ASIDE=$S.aside-$(date -u +%Y%m%dT%H%M%SZ); mkdir -p -m 0700 "$ASIDE" && find "$S" -mindepth 1 -maxdepth 1 ! -name lock ! -name taken.jsonl -exec mv -t "$ASIDE" -- {} +' &&
  echo "moved aside" || echo "stopped: a run of the helper holds its lock, or there is no state to move"
# moved aside
```

Its `stopped:` is one of two cases, with opposite next steps, which this asks root, and prints
root's answer alone:

```bash
sudo sh -c 'if test -d /var/lib/zab-files-update; then echo there; else echo none; fi'
```

- `none`: there is no state to move. Paste the block.
- `there`: a run of the helper holds its lock: wait for it to end, then the command again;
  unless `mkdir`, `find` or `mv` printed a line of its own above, which says why it failed.
- neither (sudo's own line): nothing was asked. Change nothing, and find out why sudo
  fails.

**Why before any paste.** The failed attempt may have left `switch-pending` there, and an
update by hand leaves exactly the layout that the helper's recovery reads as a switch cut
before its checks: `/opt/zab-files` and `.old`, no `.new`. A paste runs that recovery before it
looks at anything else, and would roll the update by hand back. With the state aside there is
no marker, and no recovery has anything to act on. Where the failed attempt left no marker, a
paste before the move is refused, with nothing changed: `v… runs here, but not as its helper
installs it`.

That directory holds what the failed attempt left: the block's mark and copies, the lock, the
status and the record, the fetched tags and a work directory, a marker of a cut switch or
rollback, and `taken.jsonl` where the helper ever took a request. Nothing needs the rest: the
command leaves the directory, root's and 0711, with its lock and `taken.jsonl` alone. Once
the rest is aside, the host is one that has the helper, staged by hand, with no state but
that record: the bootstrap's case before #1139. The helper's first run says
`ready`, with the release that runs. `!version` says `· unknown` for such a host, since an
update by hand records no `FILES_TREE`, until its first in-band update: the `!upgrade-files`
of the next release (one of the release it runs already is refused, as not newer).

**Before you log out of A, a fresh login with the dedicated key alone**, in B. B has no
`FILES_HOST` yet (A's was the host's own shell): the block sets it, and says which of three
things happened.

```bash
FILES_HOST=<host>
SAID=$(ssh -o GlobalKnownHostsFile=/dev/null -o IdentitiesOnly=yes -o ForwardAgent=no -o ConnectTimeout=20 -i ~/.ssh/zab-deployer ubuntu@"$FILES_HOST" true 2>&1) &&
  echo ok || case $SAID in
    *"Permission denied (publickey"*) echo "refused: the host answered, and took no key of this login: $SAID" ;;
    *) echo "not confirmed: $SAID" ;;
  esac
# ok
```

- **`ok`**: the dedicated key logs in. Log out of A when you are done there.
- **`not confirmed: …`**: ssh ended without a refusal of the key, and the block can't tell
  where it stopped: before it offered the key (a name that doesn't resolve, a connection that
  times out or is refused, a host key it doesn't know), or after (`Connection reset by peer`,
  `Connection closed by …`). **Nothing is put back.** Stay logged in in A, and read ssh's line.
  Check `FILES_HOST`, and that port 22 is still open to this network's address (a hotspot's can
  change: open again, *SSH to the files host*); then run the block again.
- **`refused: …`**: run it once more if ssh asked for the key's passphrase, which may have been
  mistyped. Refused again: stay logged in in A, which is the way in, put the keys back there
  (below), then find out why.

After `refused` twice, and never after `not confirmed`, in A:

```bash
[ ! -e ~/.ssh/authorized_keys.before-bootstrap ] || cp -p ~/.ssh/authorized_keys.before-bootstrap ~/.ssh/authorized_keys
```

`authorized_keys.before-bootstrap` keeps the file as it was (with its mode), for break-glass; sshd
never reads it. The block makes it when it takes a key out; a file that held the dedicated key
alone has none, and nothing to put back.

**Break-glass, later** (port 22 opened again, as in *SSH to the files host*): stop the helper's
timer first, and wait for a run under way to end, so that it doesn't act on the host while you
do (it starts `zab-files` again within a minute when a broken status has nothing left to put
right). The helper is a oneshot, `activating` while it runs: the loop waits until it is
`inactive` or `failed`. The timer is disabled too, so that a reboot meanwhile doesn't start it
again. Enable and start it again last, once the staged server's two directories are made
again, should the work have removed them (the helper's next update needs them before it
starts). After a change of what runs, first the status, as *Updating a running server*'s step 8
moves it aside, and after the timer, its wait for the status the helper writes:

```bash
sudo systemctl disable --now zab-files-update.timer &&
  until s=$(systemctl show -p ActiveState --value zab-files-update.service); [ "$s" = inactive ] || [ "$s" = failed ]; do sleep 5; done && echo idle
# idle
# … the break-glass work …
sudo systemd-tmpfiles --create /etc/tmpfiles.d/zab-files-update.conf &&
  sudo systemctl enable --now zab-files-update.timer &&
  systemctl is-active zab-files-update.timer
# active
```

**Then, on GitHub, unless that key is there already,** add the block's last line as a deploy
key of `$SCRATCH`, **with write access** (Settings, Deploy keys): the selftest and the share
probe push there, and nowhere else. It is there already when the block ended `ok: the selftest's
deploy key pushes to <scratch> already` (a host without the helper, whose first install pushed
with it), or when an earlier paste had you add it: GitHub refuses a key twice.
Then close port 22, in B, for good (*SSH to the files host*, Close). B still holds `P` and `FR`,
and `FSG` with the blocks; a terminal opened since sets them again first, as that section's
blocks do. From here on, `!upgrade-files` in `#zab-admins` updates the host, and
`curl -fsS https://<host>/_zab/update/status.json` says what it runs: what the helper last
installed, or, after a change by hand, what runs then (*Updating a running server*, step 8,
makes it say so).
