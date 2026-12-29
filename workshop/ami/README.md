# Workshop AMI

`build.sh` prepares a fresh Ubuntu 24.04 (amd64) instance so that an image of it is the workshop
AMI: system packages, the `agent` user (passwordless sudo, lingering), `uv` with a Python
environment (`~/venv`), the pinned Codex CLI and Claude Code with their updaters off and the LMFDB
MCP server configured, zab (the `setup-repo` and `preflight` tools; the bridge itself is
configured at rollout, [`workshop/admin/README.md` §2](../admin/README.md#2-push_configpy)), **PARI/GP 2.17.4 built from source** with
the elldata, galdata, seadata, galpol and nflistdata packages (sha256-pinned), GAP, and optionally
**Magma** and **SageMath 10.9**; TeX Live, Lean
v4.36.0 with a ready Mathlib workspace, lean-lsp-mcp for both agents,
comparator (with landrun, lean4export and nanoda), Codex's `codex-code-mode-host`, and one
instruction file for both agents. `files/` holds what the build installs besides packages: the
instructions, the smoke-test sources and the `comparator-run` wrapper; `build_ami.py` copies it
as `ami-files.tar.gz` (`AMI_FILES`), and by hand `build.sh` finds it next to itself.

Issue #474 widens the stack beyond number theory: Macaulay2 from its PPA's pinned packages
(["Macaulay2's packages"](#macaulay2s-packages) says how to move to a newer one),
Singular, polymake, Maxima, R, Octave and the figure tools from noble, atlas from source, a
hash-pinned venv (`files/venv-requirements.in` says how to recompile it) and
HomotopyContinuation.jl. `files/tools.toml` lists every tool with a version command and a small
computation; the build runs them all through `files/bin/tools_manifest.py` and writes
`/etc/zab/tools.json` (with `IMAGE_NAME`, from `--name`) only if every one passes, and `--smoke`
runs them again on the fresh instance. To check one tool on a VM, as agent with the services'
`PATH` (sudo's own `PATH` lacks the venv, elan and `~/.local/bin`):

```bash
w=/usr/local/share/workshop
sudo -u agent -H env -i HOME=/home/agent USER=agent LOGNAME=agent SHELL=/bin/bash LANG=C.UTF-8 \
  PATH=/home/agent/venv/bin:/home/agent/.elan/bin:/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin \
  /usr/bin/python3 $w/bin/tools_manifest.py check --source $w/tools.toml \
  --manifest /etc/zab/tools.json --have magma,sage --only Macaulay2
```

`build_ami.py` drives the whole build from your laptop: it launches one builder, copies the
script and the files named below, runs it, creates the image, terminates the builder, and with
`--smoke` launches one instance from the new image, runs the smoke test (below, including a
reboot, so that Magma's licence is known to hold again after one) and terminates it. Nothing else
outlasts the build (DECISIONS D21), and every resource it creates carries the build's `--tag`
tags ("Build", below).

## What the image holds

- **Users.** `ubuntu`, for administration, with the deployers' keys ([`workshop/aws/README.md`](../aws/README.md#launchpy),
  `--admin-key`). `agent`, the participant's: passwordless `sudo`, so that the agents can install
  software, and lingering (`loginctl enable-linger agent`), so that its user services run without
  a login.
- **System packages** (`build.sh` step 1): build tools, git, Python 3, `pipx`, tmux, screen, htop,
  ripgrep, jq, `ssh-import-id`, the GMP, readline and FLINT headers, and GAP with its data
  packages. **TeX Live 2023** from noble (step 1b): the collections `build.sh` lists, about 3.3 GB,
  against 7.95 GB for `texlive-full`, of which 2.5 GB is documentation (DECISIONS D22).
- **PARI/GP 2.17.4 from source** into `/usr/local`, with GMP and readline, and the data packages
  elldata, galdata, seadata, galpol and nflistdata, each checked against a recorded sha256
  (DECISIONS D18), from their release (["PARI's data packages"](#paris-data-packages)) or else
  the PARI site. The source comes from the PARI site or, where that gives no copy with the sha256
  `build.sh` records, from Debian's archive, which has the same file as long as a Debian suite has
  that version, and then from snapshot.debian.org, which keeps Debian's past files (#1789).
  Ubuntu's `pari-gp` 2.15.4 stays at `/usr/bin/gp`, since GAP's
  Alnuth package (`gap-alnuth`) depends on it; the `gp` on `PATH` is `/usr/local/bin/gp`.
- **The wider stack** (#474, DECISIONS D35), so that the image serves more than number theory:
  - from noble: Singular, polymake, Maxima, R with the recommended packages, `r-base-dev`,
    tidyverse, data.table, rmarkdown, knitr and the R Jupyter kernel (`ir`), Octave, Graphviz,
    gnuplot, ImageMagick, Poppler, librsvg, Ghostscript, Z3, CaDiCaL, pandoc, and the programs
    Macaulay2 calls (4ti2, lrslib, nauty, Normaliz, TOPCOM, CSDP, cohomCalg);
  - Macaulay2, gfan and msolve, the Macaulay2 team's PPA builds, from the pinned packages of a
    GitHub release, each checked by its SHA-256 (["Macaulay2's packages"](#macaulay2s-packages)),
    held, and with their source packages in `/usr/src/macaulay2-ppa`. No apt source for the PPA
    is left on the image, so a VM's `apt-get update` never depends on Launchpad. (Images built
    before #947's fix keep the snapshot they were built with as an apt source; once Launchpad
    drops it, `apt-get update` on their VMs exits 100 until a release rollout removes it, #947);
  - atlas (the Atlas of Lie Groups and Representations software), built from a pinned commit,
    whose archive is checked by sha256, with `/usr/local/bin/atlas` loading the whole library;
  - not on the image: Wolfram/Mathematica, Agda, Rocq and Isabelle.
- **For `agent`:**
  - `uv`, and `~/venv`, pinned with hashes (`files/venv-requirements.txt`, compiled from
    `venv-requirements.in`, which lists the packages and says why each is pinned);
  - **the Codex CLI**, pinned ([SPEC §8.3](../../docs/SPEC.md#83-version-pinning)): the release package of `rust-v0.180.0` (`src/zab/pins.py`), sha256-pinned,
    in `~agent/.local/lib/codex-<version>`, with `~/.local/bin/codex` a link to its `bin/codex`,
    and the sha256 the download was checked against in
    `~agent/.local/lib/codex-<version>/codex-package.sha256`. The package carries
    `codex-code-mode-host`, through which Codex runs every tool call, and, from a newer release
    such as 0.169.1, `bin/codex-exec-server` and any other `bin/` entry its `codex-package.json`
    names. Its config:
    `approval_policy = "never"`, `sandbox_mode = "danger-full-access"`,
    `check_for_update_on_startup = false` and the LMFDB server, `[mcp_servers.lmfdb]`. The VM is
    disposable and single-purpose, and the agents need `sudo`. Three things 0.169.1 did in
    #1328's probes and 0.177.3 did again in #1532's (the test VM, Dec 7 and Dec 24: `codex exec`
    in a fresh `CODEX_HOME`, with a dummy key and no credential present, and a config of the
    probes' own, `check_for_update_on_startup = false` as here and five model providers, without
    this config's other keys; DECISIONS' verification log, #1328's T1 and T2 row, 2026-12-07, and
    #1532's row, 2026-12-24; not probed: `codex app-server`, which the bridge runs, or this
    config). First, its curated plugin sync at start: `git ls-remote` of
    `https://github.com/openai/plugins.git` with the system's `git`, then
    `https://api.github.com/repos/openai/plugins`, then the export archive at
    `https://chatgpt.com/backend-api/plugins/export/curated`, each when the one before failed;
    no URL had a query string. It logged them only where TLS failed, with the system
    store hidden or holding a throwaway CA alone; with the VM's store it logged nothing, so what
    it fetched there wasn't observed. Second, retries of a stream connection that fails, though
    the model provider set `request_max_retries = 0` and `stream_max_retries = 0`: after the
    first attempt failed, five more, 5, 10, 20, 40 and 60 s apart, each failure logged with its
    next wait (`retry_delay=`) and `Reconnecting... waiting for network`, then a sixth wait of
    60 s, which the probe's 150 s bound cut short. Third, in the one probe of each run whose log shows
    connection starts (`reqwest` at debug, with the system store hidden), two connection
    attempts to `https://ab.chatgpt.com/`, 60 s apart: each logged `starting new connection` and
    a TCP connection made, and nothing after it, so neither a TLS handshake nor a request was
    observed. The other probes' logging wouldn't have shown such attempts, so whether they made
    them isn't known;
  - **Claude Code**, pinned, with no installer run (#1413): `build.sh` downloads the pin's
    linux-x64 binary from `downloads.claude.ai`, checks it against the pin's SHA-256
    (`src/zab/pins.py`) before anything runs it, and lays it out as the native installer does,
    `~agent/.local/share/claude/versions/<version>` with `~/.local/bin/claude` a link to it, as
    a rollout's `agent_clis.py` does on a VM. Before the first `claude`, it checks the link and
    the file again and stops on another (#1328); it keeps no other version there. In
    `~agent/.claude.json` it sets the three keys `claude install` would (`installMethod`,
    `autoUpdates`, `autoUpdatesProtectedForNative`), so that `claude doctor` doesn't advise
    running it.
    `/etc/claude-code/managed-settings.json`,
    which the participant's own settings can't override, sets `DISABLE_AUTOUPDATER=1` and
    `DISABLE_UPDATES=1` (#1413) and turns claude.ai connectors off. By the first, the CLI's
    background update check is off; by the second, `claude update` and `claude install` refuse,
    with `Updates are disabled by your administrator. Contact your IT team to get the latest
    version.` It sets `cleanupPeriodDays` to 3650 (#1811): by default Claude Code deletes a
    session's transcript, a topic's conversation, 30 days after its last use.
    It also sets `CLAUDE_CODE_CERT_STORE=system` (#882), so the
    requests that take Claude Code's own CA list trust the system store alone, not also its
    bundled roots, unless the system store is empty. On 2.1.283, the pin before v0.2.22, those
    requests were seen to include the messages API and its settings fetches, and by a reading
    of its bundle a request without that list, such as a plain `fetch`, got the bundled roots,
    emSign ECC Root CA - G3 among them (#859). On 2.1.311, the pin from v0.2.22 to v0.2.28, what
    the setting does was probed on the test VM: DECISIONS' verification log, #1328's T1 and T2 row
    (2026-12-07). A byte search found none of G3's forms in 2.1.311 (DECISIONS 2026-12-07), nor in
    2.1.358, the pin since (#1939's G3 row of 2026-12-27); G3's SHA-256 is in both, on the CLI's
    own root deny list (#1328), so a grep for that fingerprint finds it.
    The LMFDB server is added at user scope. The bridge sets its own
    permission mode ([SPEC §9.5](../../docs/SPEC.md#95-permissions)). Both CLIs are upgraded by a rollout
    of a release whose pins are the new versions ([SPEC §8.3](../../docs/SPEC.md#83-version-pinning)):
    its `agent_clis.py` downloads each pinned file, checks it and links it itself, running
    neither `claude install` nor `claude update`, so `DISABLE_UPDATES` doesn't stop it;
  - **zab**, from the release tag (`--zab-tag`) or a wheel built from it (`--zab-wheel`), for
    `zab setup-repo`, which `provision_repos.py` runs on each VM, and `zab preflight`;
  - **Lean 4:** elan, Lean v4.36.0, and `~/lean/workspace`, a Lake project on Mathlib's tag
    `v4.36.0` with its cache built; `lean-lsp-mcp` for both CLIs (Codex's with a 900 s tool
    timeout); no plugin installed for either agent, beside Claude Code's own built-in ones
    (DECISIONS D47, #1302: the images from AMI v2 (D22) through the Nov 18 one carry
    lean4-skills' `lean4` plugin for Claude Code, and for Codex where its best-effort install
    succeeded, and the VMs launched from them keep it. A rollout installs the agents'
    instructions on those VMs too, so `files/agent-instructions.md` keeps one sentence for them,
    on purpose: "If the lean4 plugin is installed, its advice to prime a cache … doesn't apply on
    this VM". It goes, with its line in `tests/workshop/test_ami.py`, once no VM has the plugin
    (#1328). A build on such an image, `--base-ami`,
    stops in step 6, as it does on any plugin installed, since it removes none, and when it
    can't read Claude's plugin list or Codex's `config.toml`); comparator with
    landrun, lean4export and the nanoda kernel in `/usr/local/lib/comparator`, run through
    `comparator-run` in a systemd user unit without `AF_UNIX`, for Lean v4.36.0 projects only
    (an image built before #1539 has Lean v4.34.1 and its comparator, for v4.34.1 projects only;
    a rollout tells each VM's agents their own version, from its tools list);
  - **Julia 1.12.7 and Oscar 1.8.2**, precompiled, with HomotopyContinuation.jl added to Oscar's
    environment;
  - **SageMath 10.9** (conda-forge, `python=3.12`, `--with-sage`), on Miniforge 26.9.4-2, whose
    installer is checked against its SHA-256 before it runs (#1413); a `--base-ami` builder that
    has a `~agent/miniforge` already keeps that one, unchecked. `~agent/.local/bin/sage` is a
    wrapper (`files/bin/sage`) that puts the Sage environment's `bin` first on `PATH`, as `conda
    activate` does, so that Sage's `giac(…)`, `r(…)` and `gap(…)` find Sage's own programs. An
    image built before the wrapper has a link there instead, which a rollout replaces with the
    wrapper ([`workshop/admin/README.md` §2.2](../admin/README.md#22-the-agents-instructions-the-tools-list-and-the-sage-wrapper));
  - **Magma**, under the deployer's licence (below): the installation tree in `/usr/local/magma`,
    with `magma` linked into `/usr/local/bin`;
  - **the agents' instructions:** `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, one text
    (`files/agent-instructions.md`). The image's copy is a starting point only: every rollout
    installs the current text, with a tools section made from the VM's list of its software
    ([`workshop/admin/README.md` §2.2](../admin/README.md#22-the-agents-instructions-the-tools-list-and-the-sage-wrapper)).
- **The tools manifest,** `/etc/zab/tools.json`, world-readable (DECISIONS D34):
  `{"schema": 1, "image": <the build's --name>, "built": <UTC date>, "tools": [{"name",
  "version", "area", "call", "summary"}, …]}`, the tools grouped by area, the areas in their fixed
  order. `!tools` and the agents' instructions are made from it. Its source, `files/tools.toml`,
  holds each tool's version command and a small real computation with its expected result, and
  documents the areas. At the end of the build, `files/bin/tools_manifest.py` runs every check as
  `agent` with the services' `PATH` and writes the manifest only if all pass: a tool that fails
  fails the build. A tool present twice, such as GAP, Singular or polymake (apt's and Oscar's),
  has an entry per copy, each saying when to prefer it. Every `call` is a command to paste:
  interpreters that would wait at their prompt after a script (gp, GAP, Magma, Singular) take
  `</dev/null`, `latexmk` takes `-interaction=nonstopmode -halt-on-error`, and atlas reads its
  script on stdin (`atlas < file.at`). The LMFDB is the one remote tool: its check is tried three
  times, and a server down for all three fails the build.

The image's disk, network, metadata and tags are the launch's ([`workshop/aws/README.md`, "The
VMs"](../aws/README.md#the-vms)). The first boot (below) applies the swap file, the update pins and the MCP setup again, so
that they hold on images built before them.

## The image's footprint

A VM's disk held about 44 GB on its first day before #997: 36 GB of image (measured on the
check build of Nov 8, by directory, on issue #997) and the 8 GiB swap file of its first boot,
which `df` counts as used. The image now leaves out what nobody runs, each saving in the build's
log (`freed … MiB`, from `build.sh` steps 12b and 12c):

- **Package documentation** (about 0.45 GB of the 0.7 GB in `/usr/share/doc`, most of it TeX
  Live's package manuals, so `texdoc biblatex` and the like find nothing; CTAN has them):
  `/etc/dpkg/dpkg.cfg.d/zab-no-doc`, written before the first package is installed, leaves
  `/usr/share/doc` out of every package but its copyright file, and keeps Macaulay2's tree
  whole, since the macaulay2 package builds `help`'s databases from the dumps there (the build
  checks they exist). Man pages and info files stay.
  The file stays on the image, so a package an agent installs on a VM gets no documentation
  either; `sudo rm /etc/dpkg/dpkg.cfg.d/zab-no-doc` and `sudo apt-get install --reinstall
  PACKAGE` bring a package's back.
- **conda's package cache** (`conda clean -afy`, up to 1.44 GB): the Sage environment is
  unchanged, since it holds hard links or copies of the cache's files, not symlinks (the build
  stops if the clean leaves one dangling).
- **apt's package cache.**
- **Mathlib's downloaded archives**, `~/.cache/mathlib` (0.47 GB), its own step (12c): a
  project on the shared Mathlib builds from the unpacked files, and the smoke test runs a new
  project's first `lake build` with no network at all. `lake exe cache get`, which the agents'
  instructions forbid in such a project, would download them again.

With these and the first boot's 5 GiB swap file (below), a new VM's first day should take about
40 GB: half of the 80 GiB root that `launch.py` gives since #998, from which a filling disk grows
by itself at 85% (docs/ADMIN.md §3.4). The next check build measures the image's part, its smoke
test's `disk used`; the swap file is a launched VM's, made by its first boot, which the smoke
instance doesn't run (it gets no user data).

**The swap file is 5 GiB** (8 GiB before #997), made by the first boot where no `/swapfile` is
on already. Its job was to keep a big Magma or Sage job from getting an agent or the bridge
OOM-killed. Swap only delays an out-of-memory kill, and the kernel's OOM killer picks the
largest process, usually the job. What took the bridge down with the job was systemd's default
policy: when any process of a unit is OOM-killed, it stops the whole unit. The agents' commands
run in the bridge's unit (Claude's) and in the Codex daemon's, so both units now carry
`OOMPolicy=continue` (`zab service install`,
[SPEC §13.3](../../docs/SPEC.md#133-systemd-user-units-linux)): the job alone ends, and its turn
sees it killed. The size is by SPEC §7.10's peak, every turn in Lean at once, at the sizes measured
on Dec 24: 37.1 GB with one part of Mathlib in each turn's file, 4.2 GB beyond the VM's 32.9 GB,
which the kernel moves out of memory, idle processes' first, such as the Codex threads'
`lean-lsp-mcp` children (about 54 MB each). 5 GiB (5.37 GB) holds that with 1.1 GB to spare. It
doesn't hold 20 turns with `import Mathlib` each, 42.7 GB, but 17 of them; 8 GiB would hold 19.
Past the limit the OOM killer takes a background job first, if one runs (SPEC §7.14), then a Lean
server or a `claude`, and its turn sees it killed. A job that outgrows the VM's memory is killed
after 5 GiB of swap instead of 8, and alone. The swap's size doesn't change the bill, only the
volume's headroom.
The arithmetic, and why not `OOMScoreAdjust=`: DECISIONS, 2026-11-08.

## First boot

`launch.py` gives every VM a cloud-init script, rendered per roster row from `aws_common.py`'s
templates, every value shell-quoted. It runs once, as root, at the instance's first boot, without
`set -e`, so that every step runs even when an earlier one fails:

1. the hostname `ws-<slug>`;
2. the deployers' keys for `ubuntu` (`launch.py --admin-key`);
3. git's defaults for `agent`, from the roster's names and e-mail (required): those of the
   participant's own commits, over SSH for example. The agents' commits carry their bot's name
   and e-mail instead ([SPEC §5.5](../../docs/SPEC.md#55-commit-identity-issue-214));
4. `~/work`, and `/etc/zab-participant.json`, the VM's own record of its owner (its slug and
   checkout), which `push_config.py` and `provision_repos.py` check before they change anything;
5. then, idempotently, the decisions taken after the image was specified, mirrored in
   `build.sh`:
   - a 5 GiB swap file, `/swapfile` (`fallocate -l 5G /swapfile`, then `mkswap` and `swapon`,
     and an `/etc/fstab` line with `nofail`), where no `/swapfile` is on already: Ubuntu's
     images have none, and it holds what a VM's busiest moment needs beyond its memory. VMs
     launched before #997 keep their 8 GiB file
     (["The image's footprint"](#the-images-footprint) says why 5 GiB);
   - Claude Code's updates off (`DISABLE_AUTOUPDATER`, and `DISABLE_UPDATES` since #1413, in the
     managed settings), claude.ai connectors off, its own CA list on the system store
     (`CLAUDE_CODE_CERT_STORE=system`, #882), and its transcripts kept (`cleanupPeriodDays`
     3650, #1811), merged into the file with every other key kept.
     A file that isn't a JSON object is left as it is;
   - Codex's update check off, `check_for_update_on_startup = false`, written at the top of
     `config.toml` so that it stays a root key, and the LMFDB server, `[mcp_servers.lmfdb]`;
   - the LMFDB server for Claude Code, `claude mcp add --transport http --scope user lmfdb`, as
     `agent`, bounded by `timeout` and logged to `/var/log/zab-first-boot.log`; the
     participant's first sign-in still runs Claude Code's onboarding;
   - the volume's warm-up: a volume restored from the image's snapshot fetches each block from S3
     on its first read (a fresh VM's first `import Mathlib` ran past 15 minutes, against seconds
     once read). A transient unit, `zab-warm-volume`, reads the big trees once, Lean's first, in
     parallel at the lowest priority (`aws_common.WARM_PATHS`), then writes how long it took to
     `/var/log/zab-warm.log` and marks its end with `/var/lib/zab-warm.done`.

A spare (`--spares N`, tagged `participant=zab-spare-N`, a name no roster slug may take) gets the
same script without the participant's identity: no git defaults, and `zab-spare-N` in its record,
which a hand-over rewrites (`push_config.py --adopt-spare`). There is no key import: participants
get no SSH, and the roster's GitHub columns play no part in the first boot.

## The images

**Which image a workshop launches from.** The admin server launches a workshop's VMs from the
`ami` of its entry in `admin.toml` (`_build_launch` in `src/zab/admin/actions.py` passes it to
`launch.py --ami`). An entry keeps its `ami` until a global admin's `!set-workshop <ws>
ami=newest` moves it to the region's newest, picked by the same `newest_image` ([ADMIN
§2.10](../../docs/ADMIN.md#210-changing-a-workshops-entry-set-workshop-show-workshop-1043)); a new one
gets its region's newest scoped image:

- **Each region set up for the fleet** holds dated copies of the workshop image,
  `zab-fleet-YYYYMMDD`, made by the account owner, the image and its snapshots tagged with the
  fleet's scope (`zab-scope=<[global] scope>`; [BOOTSTRAP §6.1](../../docs/BOOTSTRAP.md#61-the-fleets-security-group-and-image-per-region)). A new region gets a copy of the
  newest scoped image of a region set up already ([BOOTSTRAP §6.5](../../docs/BOOTSTRAP.md#65-a-new-region-end-to-end)).
- **`!new-workshop` takes the region's newest** for the new entry ([ADMIN §2.9](../../docs/ADMIN.md#29-adding-a-workshop-new-workshop)), as `!set-workshop ami=newest` does for an existing one: `newest_image`
  (`workshop/admin/new_workshop.py`, which `region_setup` calls) asks `find_images` (`workshop/aws/aws_common.py`) for this
  account's `available` images in the region that carry every fleet-wide scope tag, the scope and
  `[global]`'s extra `tags`, and takes the one with the latest `CreationDate`. When two share the
  latest `CreationDate`, both are named and the plan is refused.
- **A rebuild** of the fleet's image needs the account owner's go (D21, D35).

To see what `!new-workshop` would take, list each region's scoped images, oldest first, with the
account owner's profile and the fleet's scope ([BOOTSTRAP §0](../../docs/BOOTSTRAP.md#0-the-values-you-choose)'s `$P` and `$SCOPE`); for each extra
tag in `[global] tags`, add a `Name=tag:<key>,Values=<value>` filter. The last line under each
region is the one it takes, and if the last two have the same `CreationDate`, the plan is refused:

```sh
for R in <region> <another region>; do       # [global] regions
  echo "== $R"
  aws ec2 describe-images --profile "$P" --region "$R" --owners self \
    --filters "Name=tag:zab-scope,Values=$SCOPE" Name=state,Values=available \
    --query 'sort_by(Images,&CreationDate)[].[ImageId,Name,CreationDate]' --output text
done
```

**Record your own images,** in your own notes, not in this repository: for each image you build,
its name and AMI ID, the region, the build's date, the release it installs (`--zab-tag`), whether
it has Magma and SageMath, how many tools its manifest checked, and the smoke test's result
(warm-up time, disk used, before and after the reboot); then, for each region, the `zab-fleet-…`
copies made from it ([BOOTSTRAP §6.1](../../docs/BOOTSTRAP.md#61-the-fleets-security-group-and-image-per-region)), and which workshop's entry names which. A copy is what a
workshop launches from; the image you built is only its source.

## Build

From your laptop, in [BOOTSTRAP §2.1](../../docs/BOOTSTRAP.md#21-the-key)'s terminal, with the account owner's profile, `$P`
([BOOTSTRAP §1](../../docs/BOOTSTRAP.md#1-prerequisites-on-the-laptop)), in the region you build in. The image installs zab from a release tag, `--zab-tag vX.Y.Z`, of the public repository
(`--zab-repo`, or `ZAB_REPO`, names another). `--name` is the image's name, which
`/etc/zab/tools.json` records: a generic one such as `zab-workshop-<YYYYMMDD>`. `--tag` sets the
tags of everything the build creates, the image and its snapshots included. It is required,
with `--region` and `--name`: pass your own, such as `--tag zab-build=ami`. Never `zab-scope=…`:
[BOOTSTRAP §6.1](../../docs/BOOTSTRAP.md#61-the-fleets-security-group-and-image-per-region)'s copy of the image is what joins the fleet's scope.

```bash
uv run --with boto3 python workshop/ami/build_ami.py --profile "$P" --account-id <12 digits> \
    --region <region> --name zab-workshop-<YYYYMMDD> --zab-tag vX.Y.Z --tag zab-build=ami \
    --ssh-public-key ~/.ssh/zab-deployer.pub \
    --magma-dir /opt/magma --magma-passfile <Magma's licence file for these instances> \
    --magma-licence-setup <your licence setup script, if your licence needs one> \
    --with-sage --smoke --dry-run                          # the plan; then the real run, detached:
setsid nohup uv run --with boto3 python workshop/ami/build_ami.py … --with-sage --smoke \
    > ~/ami-build.log 2>&1 < /dev/null &
tail -f ~/ami-build.log                                    # "AMI ami-…" appears as soon as the image is requested
```

Magma and SageMath are optional: leave out the `--magma-…` options, or `--with-sage`, to build
without them. A release the builder can't fetch, such as one of a private repository, goes in as a
wheel built from its tag instead: `--zab-wheel dist/zulip_agent_bridge-X.Y.Z-py3-none-any.whl`.
A Codex release other than the pinned one (`src/zab/pins.py`) needs its package's sha256 too, which `build.sh`
checks the download against (`build_ami.py` refuses the version without it). GitHub gives it as
the release asset's digest (or run `sha256sum` on the package once you've downloaded it to a
file). If the lookup fails, the value is empty, and `build_ami.py` refuses an empty one:

```bash
--codex-version 0.169.1 --codex-sha256 "$(gh api repos/openai/codex/releases/tags/rust-v0.169.1 --jq '.assets[] | select(.name == "codex-package-x86_64-unknown-linux-musl.tar.gz") | .digest | ltrimstr("sha256:")')"
```

Likewise a Claude Code release other than the pinned one needs `--claude-sha256`, the sha256 of
its `linux-x64` binary, which `build.sh` checks the download and the installed binary against
(#1328, #1413), and so do the smoke tests, `--smoke-only`'s included. The release's
`manifest.json` gives it, and Anthropic signs that manifest. `claude_pin.py` downloads the
manifest, its signature and Anthropic's release key, and prints the checksum only if `gpg` finds
the signature valid and by the key whose fingerprint Anthropic's setup page gives ("Binary
integrity and code signing", https://code.claude.com/docs/en/setup):
`31DD DE24 DDFA B679 F42D 7BD2 BAA9 29FF 1A7E CACE`. A failed check prints why, and gives an empty
value, which `build_ami.py` refuses. For release X.Y.Z:

```bash
--claude-version X.Y.Z --claude-sha256 "$(python3 workshop/ami/claude_pin.py X.Y.Z)"
```

At a pin bump, `python3 workshop/ami/claude_pin.py X.Y.Z` prints the value of `CLAUDE_SHA256` for
`src/zab/pins.py` and `build.sh`.

**Pre-flight on the building machine** (about 10 minutes):
1. `aws sts get-caller-identity --profile "$P"` shows the account; `--account-id` is required, and
   is compared with it before anything is created.
2. Magma: `/opt/magma` (resolved if a symlink) holds `magma.exe`, the `magma` driver, `libs/`
   and `package/`; the driver computes its `ROOT` from its own path (`grep -n 'ROOT\|PASSFILE'
   /opt/magma/magma`), and `build.sh` refuses one that still refers to `/opt/magma`. If you
   pass a licence setup script, read it (below): the build runs it as root and, beyond its
   `#!` line, doesn't read it.
3. `gh auth status` shows you logged in with read access to the releases of the Macaulay2
   packages and PARI's data packages (["Macaulay2's packages"](#macaulay2s-packages),
   ["PARI's data packages"](#paris-data-packages)); the build fetches and checks them first,
   before anything is created in AWS.
4. Pass `--my-ip` if an HTTPS proxy is in use.
5. `--dry-run` first, then the detached run above.

The build checks Claude Code's `Auto-updates: disabled` itself, on the builder and on the smoke
instance: nothing of the agents runs on the building machine.

**To stop a build,** run the `kill <pid>` that its log gives near the start (`to stop this build,
and end its instance: kill <pid>`), then wait for the log's `terminating i-…` and for the
process to end: a `WARNING` after that names what to remove yourself. Ctrl-C, or a signal to the
whole process group, does the same (#1445): the first `SIGINT`, `SIGTERM` or `SIGHUP` terminates
the instance and deletes the group and the key pair, `--keep` or not, and later ones are ignored.
An image already requested stays, and AWS may go on making it. Two things can leave the instance
running: `kill -9`, which runs no cleanup, and a cleanup that can't reach AWS, which tries the
termination 12 times, 10 s apart, then says `WARNING terminate i-… yourself`.

The run is detached so that a closed session cannot kill it half-way. If its process is lost all
the same, the builder itself halts, and so terminates, after four hours (`shutdown -h +240` with
`InstanceInitiatedShutdownBehavior=terminate`; the smoke instance after 90 minutes). The group and
the key pair stay. That shutdown doesn't cover everything: it is set by the first ssh session
(`safety shutdown in … min` in the log), cancelled on the builder just before the image is taken
(`builder cleaned` in the log), and set again after the smoke instance's reboot. An instance whose
build is lost outside it runs, and is billed, until you terminate it, so look for one tagged
`role=ami-build` after any build that didn't end by itself or that lost its connection to AWS.
A wheel
must be built from the release tag, not from `main`: `build_ami.py` refuses a wheel whose version
does not match `--zab-tag`.

- The account's credential is the owner's profile, `$P`, through IAM Identity Center where the
  account uses it, so that no long-lived key sits on the laptop ([BOOTSTRAP §1](../../docs/BOOTSTRAP.md#1-prerequisites-on-the-laptop), step 4). Never put
  an AWS key in a repository, a log or Zulip.
- The builder is an `m7a.xlarge` from the latest Canonical Ubuntu 24.04 amd64 image, 80 GiB
  gp3, the fleet's root (`aws_common.ROOT_GB`, #998: EC2 launches no volume smaller than the
  image's snapshot; it was 100 GiB, and an image built so launches, and is smoke-tested with
  `--smoke-only`, on 100 GiB), IMDSv2 required, no IAM role, in a temporary security group that admits SSH from the
  building machine's egress address only, with a temporary key pair imported from `--ssh-public-key`.
  Its default, `~/.ssh/id_ed25519.pub`, is usually a personal key: pass the dedicated key's,
  `~/.ssh/zab-deployer.pub`, whose agent in [BOOTSTRAP §2.1](../../docs/BOOTSTRAP.md#21-the-key)'s terminal serves the build's ssh. The build's ssh and scp read neither `~/.ssh/config` nor the system's ssh config (`-F /dev/null`), so a proxy or an identity set there doesn't apply: the agent, or `--ssh-key-file`, serves the key. Group and key pair are deleted at the end, also on failure.
- **The host key** that `ssh-keyscan` reads from the builder, and later from the smoke
  instance, is checked against the fingerprints cloud-init prints to that instance's console,
  before the first ssh session, and pinned under the instance's ID (`HostKeyAlias`), so that
  each instance's sessions accept its own key alone, even at an address AWS gave the builder
  before. The build reads the latest console output (`Latest=True`; the default output of a
  Nitro instance stays empty), which shows them about a minute after ssh answers (DECISIONS'
  verification log, 2026-10-05), 61 times, 15 s apart (about 15 minutes, plus the reads' own
  time), as long as `launch.py` waits for them. The log then shows `host key SHA256:… matches the console output`, once for the
  builder and, with `--smoke`, once more for the smoke instance (`--smoke-only`: that one
  alone). Nothing is trusted on first contact (#1445): either stop below ends the build at that
  instance, before anything is copied to it or run on it, and terminates it (`--keep` leaves
  it). After `ERROR RuntimeError: pinned host key SHA256:… is not in the console output {…}`,
  the key that answered the scan is not one the instance's console printed: most likely something
  other than the instance answered it. Find out what before you build again, rather than simply
  running the build again. After `ERROR RuntimeError: the console of i-…
  showed no host key fingerprints in 61 reads, 15 s apart: …`, run the build again with
  `--keep`, read the kept instance's console with `aws ec2 get-console-output --profile "$P"
  --region <region> --instance-id i-… --latest --output text`, then terminate it and delete its
  group and key pair, as the `--keep` line says (no safety shutdown was set on it). A stop at
  the smoke instance comes after the image: `--smoke-only ami-…` tests it again. A `--base-ami`
  whose cloud-init doesn't print the fingerprints can't be built from.
- The Magma files are copied for the build only: the installation tree is tarred without any
  licence file, and the licence and the licence setup script go up separately (`chmod 0600` and
  `0700`). The last command on the builder, right before the image is taken and checked so that a
  failure prevents imaging, removes the licence, the tarballs, the scripts, the wheel and both
  `authorized_keys` files cloud-init wrote for the building machine's key (root's forced-command
  copy included), so no VM accepts that key for `ubuntu`. **Never commit the Magma files**
  (`.gitignore` refuses `workshop/ami/magma*`).
- `build.sh` takes about 70 minutes on the builder: PARI from source, conda for Sage, the 1 GiB
  Magma copy, TeX Live (about 3.3 GB), Lean with the Mathlib cache (about 12 GB) and the wider
  stack. `--smoke` adds a fresh instance's boot, warm-up and checks, before and after a reboot.
  `build.sh` is idempotent. `--keep` leaves a failed builder running for inspection, without the
  step's downloads, and with its group and key pair, which you then delete. It may have no
  safety shutdown: one kept after a host-key stop has none yet, and one kept once the builder was
  cleaned for the image has none any more. Then it runs, and is billed, until you terminate it.
- The builder is `--instance-type` (default `m7a.xlarge`); the smoke instance runs on the fleet's
  type, `--smoke-instance-type` (default `m7a.2xlarge`, DECISIONS D23). Both must be Nitro-based
  types, as the defaults are: the host-key check reads the latest console output, which EC2
  supports on Nitro-based instances only (the EC2 User Guide's "Instance console output"); on
  another type nothing documents what that read returns, and the check fails closed.
- `--smoke-only ami-…` runs just the smoke test against an existing image (`--assume-magma`,
  `--assume-sage` say what it contains).

**The permissions it needs.** The account owner's profile has them. A profile of its own for
the build needs these EC2 actions, on `*` (the build makes and removes its own resources, whose
IDs it learns as it goes), and nothing else:
- reading: `ec2:DescribeImages`, `ec2:DescribeVpcs`, `ec2:DescribeSubnets`,
  `ec2:DescribeInstances` and `ec2:GetConsoleOutput` (the host key's fingerprints);
- the temporary group and key pair: `ec2:CreateSecurityGroup`,
  `ec2:AuthorizeSecurityGroupIngress`, `ec2:DeleteSecurityGroup`, `ec2:ImportKeyPair` and
  `ec2:DeleteKeyPair`;
- the builder and the smoke instance: `ec2:RunInstances` and `ec2:TerminateInstances`;
- the image: `ec2:CreateImage`;
- `ec2:CreateTags`, for the tags given at each creation: the group, the key pair, the instances
  and their volumes, the image and its snapshots.

`sts:GetCallerIdentity`, the account check, needs no permission. No `iam:` action: the builder
and the smoke instance have no role. `--smoke-only` needs the same but `ec2:CreateImage`.

Knobs are environment variables of `build.sh` (see its header); `build_ami.py` sets them from its
options. By hand, the equivalent is `scp` of the files to the builder and
`ssh ubuntu@<builder> 'ZAB_WHEEL=… M2_DEBS=… MAGMA_TARBALL=… MAGMA_PASSFILE=… MAGMA_LICENCE_SETUP=… WITH_SAGE=1 bash build.sh'`
(`M2_DEBS`: a directory of the files `python3 workshop/ami/m2_debs.py fetch DIR` leaves),
then `aws ec2 create-image … --tag-specifications 'ResourceType=image,Tags=[{Key=<key>,Value=<value>}]'`,
with the build's tags.

## Macaulay2's packages

Macaulay2, gfan and msolve come from the Macaulay2 team's PPA (ppa:macaulay2/macaulay2), whose
builds for noble are newer than noble's own. Neither the PPA nor Launchpad's snapshots of it can
serve a rebuild months later: a PPA keeps only its newest upload, and Launchpad stops serving a
snapshot about 16 days after the PPA publishes again (#945; DECISIONS' verification log,
2026-11-07). So the five packages, macaulay2, macaulay2-common, gfan, msolve and libmsolve3, and
the three source packages they were built from live in a GitHub release, and
`files/apt/macaulay2-debs.sha256` pins each file's SHA-256:

- **The release** is `deps/macaulay2-1.26.06+ds-5` (`m2_debs.RELEASE`) of the repository the
  build runs from, the one its checkout's `origin` names, or one named with
  `build_ami.py --deps-release OWNER/REPO@TAG`, such as a copy in your own repository;
  `--deps-dir DIR` takes the files from a directory instead. Without a GitHub `origin` and
  without `--deps-release`, the build stops before anything is created in AWS and says so.
- **The public zab repository has it too,** and PARI's (below), since December 27, 2026 (#1326): a
  build from a public checkout, whose `origin` is that repository, finds both by itself. For
  another repository's copy, name it, `--deps-release OWNER/REPO@deps/macaulay2-1.26.06+ds-5` and
  `--pari-data-release OWNER/REPO@deps/pari-data-20261107`, or pass the files with `--deps-dir`
  and `--pari-data-dir` (each checked against its manifest).
- **The build** fetches them on the building machine with your `gh` (`gh release download`), so
  the builder needs no credentials, checks every file against the manifest, and copies them to
  the builder as one tarball (`M2_DEBS`). `build.sh` checks them again, installs the five as
  files, their dependencies from noble, holds them (`apt-mark hold`), and puts the source packages
  in `/usr/src/macaulay2-ppa`. A missing or changed file stops the build before anything is
  created in AWS, with a message that names each one.
- **Licences.** macaulay2, gfan and msolve are GPL-2+, with parts of macaulay2 and msolve under
  other free licences (each .deb's `/usr/share/doc/<package>/copyright`). A release that carries
  the binaries carries their exact source packages beside them, and so does the image.
- **The archive** of the image built Oct 18–19, 2026: release `deps/macaulay2-1.26.06+ds-2`
  holds the packages it installed, and their sources.

**If the release is gone or a file doesn't match,** the build says which file. Restore the files
from a copy the manifest accepts, as a release of a repository you can read, and pass it to the
build. A copy `m2_debs.py fetch` left has the files' own names, which the check below reads; a
plain `gh release download` has GitHub's (`.` for `~`), which `--deps-dir` also takes:

```bash
cd <the directory holding your copy>
sha256sum --check <your zab checkout>/workshop/ami/files/apt/macaulay2-debs.sha256  # 14 lines, each OK
gh release create 'deps/macaulay2-1.26.06+ds-5' --repo <owner>/<repo> --latest=false ./*
uv run --with boto3 python workshop/ami/build_ami.py … --deps-release '<owner>/<repo>@deps/macaulay2-1.26.06+ds-5'
```

`--deps-dir <the directory>` skips the release and takes the files from the directory.

**To move to a newer Macaulay2,** while Launchpad still serves a snapshot of the PPA that has
it (pick a time, UTC, after the upload; a snapshot lasts about 16 days past the PPA's next one):

```bash
python3 workshop/ami/m2_debs.py capture --snapshot <YYYYMMDDTHHMMSSZ> ~/m2-debs
gh release create 'deps/macaulay2-<version>' --latest=false --notes-file <provenance> ~/m2-debs/*
```

`capture` checks the snapshot's InRelease with the committed key (`files/apt/macaulay2-ppa.asc`,
fingerprint `m2_debs.KEY_FPR`, through `gpg`), `Packages.gz` and `Sources.gz` against InRelease,
and each of the five .debs and the three source packages against them. It writes them to a
new, empty directory with the `InRelease` and their `SHA256SUMS`, prints the new manifest and
the tag, and refuses a set that isn't each of the five packages once, or whose binaries' own
sources (name and version) the snapshot doesn't list: a snapshot taken while the PPA was
uploading can hold a source newer than its binaries, so pick a time after both were published.
The provenance notes of `deps/macaulay2-1.26.06+ds-5` are a model. Then, in one PR: the manifest,
`m2_debs.RELEASE`, the three versions in `build.sh` step 1d and their test
(`tests/workshop/test_ami_stack.py`); and a check build with `--smoke`. GitHub stores each `~` of
a file name as `.`; the build maps the names itself.

## PARI's data packages

PARI's site names its data packages `packages/<name>.tgz`, with no version: a new upload
replaces the file, and the replaced one is kept, if at all, under a name not known beforehand
(DECISIONS' verification log, 2026-11-07). `build.sh` pins each one's sha256, so a re-upload would
stop the build. The five packages the image installs, elldata, galdata, seadata, galpol and
nflistdata, therefore have a release too, `deps/pari-data-20261107` (`m2_debs.PARI_RELEASE`)
of the repository the build runs from (its checkout's `origin`), or one named with
`--pari-data-release`, with PARI's `.asc` signatures, and `files/pari-data.sha256`, which a test
keeps equal to `build.sh`'s pins, lists them:

- `build_ami.py` fetches them with your `gh`, checks them, and copies them to the builder as
  `PARI_DATA`, as it does the Macaulay2 packages; `--pari-data-release OWNER/REPO@TAG` names
  another release, `--pari-data-dir DIR` a directory. The build needs one of them before
  anything is created in AWS: without access to such a release, download the five files from
  PARI's site into a directory and pass it with `--pari-data-dir`, which checks them against the
  pins. The public zab repository has this release too (*Macaulay2's packages*, above).
- `build.sh` puts each where its download would go, and downloads from PARI's site only a package
  that is missing there or doesn't match its pin; by hand, without `PARI_DATA`, it downloads them
  all, as before.
- **Licence:** PARI's packages page (https://pari.math.u-bordeaux.fr/packages.html) says all
  its packages are the PARI group's, distributed under the GNU GPL, version 2 or later. elldata,
  nflistdata and seadata carry PARI/GP's GPL notice in their READMEs, and galpol's README puts
  its database under the GPL; galdata has no README or licence file, so that page is its
  licence.

**To move to newer packages:** download them from `https://pari.math.u-bordeaux.fr/pub/pari/packages/`,
then, in one PR, their sha256 in `build.sh` (`PARI_DATA_SHA256`) and `files/pari-data.sha256`, a
release of the files with their `.asc` and `SHA256SUMS`
(`gh release create 'deps/pari-data-<YYYYMMDD>' --latest=false …`), and `m2_debs.PARI_RELEASE`.

## Magma's licence

Magma reads its licence file, `/usr/local/magma/magmapassfile` (`--magma-passfile`). Depending on
the licence, the host may also need some setup at every boot before Magma accepts it. zab doesn't
know what that is: the deployer supplies a script that performs it, `--magma-licence-setup`
(`MAGMA_LICENCE_SETUP`). The build installs it as `/usr/local/sbin/magma-licence-setup` (root
only) and `magma-licence.service`, a systemd oneshot that runs it as root at every boot, after the
network is up and before logins and user services start (so before the bridge and the agents),
with two minutes to finish. One that overruns gets 10 s for each of systemd's two stop signals,
so logins wait for it two and a half minutes at most once the network is up. It runs once on the
builder too, before the smoke test. The script:

- starts with a `#!` line (systemd runs it directly; `build_ami.py` refuses one without);
- runs once at every boot, so it must succeed on a boot after one where it already ran;
- must leave the instance reachable: the smoke test reboots once to prove it;
- carries what it needs itself: the build neither reads nor checks it beyond its `#!` line, and
  doesn't log it.

Without `--magma-licence-setup` Magma is installed all the same and runs where its licence file
alone suffices. Either way the smoke test checks that `echo 'print 2+2;' | magma -b` prints 4 at
the end of the build and on a fresh instance before and after a reboot, and that
`magma-licence.service` is active where the image has it; where Magma doesn't print 4, the check
asks whether its licence is accepted on that host.

## Smoke test

`build.sh` runs it at the end of the build, and `build_ami.py --smoke` on a fresh instance from the
image, before and after a reboot:

- PARI/GP: `gp --version-short` is 2.17.4, and `/usr/local/bin/gp` is the `gp` on `PATH`;
  `ellinit("11a1")` (elldata), `polgalois` in degree 8 (galdata), `ellsea` over a 31-digit prime
  (seadata), `galoisgetpol(10,1)` (galpol) and `nflist("A5", …)` (nflistdata) work; GAP's
  `SmallGroup`, and its Alnuth package, which needs `/usr/bin/gp`;
- `codex --version` and `claude --version` match the pins. With `--codex-sha256`, the hash
  recorded in `~agent/.local/lib/codex-<version>/codex-package.sha256` matches it. Before
  `claude` runs, `~agent/.local/bin/claude` resolves to the executable regular file
  `~agent/.local/share/claude/versions/<version>`, whose SHA-256 is the pin's or
  `--claude-sha256`'s; otherwise the smoke test stops there (`build.sh`'s step 6 checks it
  first, #1328). `--smoke-only` of an image with another version needs both `--claude-version`
  and `--claude-sha256`, or it is refused (#1413). `claude
  doctor` says `Auto-updates: disabled (set by env: DISABLE_UPDATES)` and `Config install
  method: native`, with no warning that the `config install method is` another (#1413: an image
  built before it fails the first in a `--smoke-only` run); both CLIs have the LMFDB server configured; `zab --version`;
  `import cypari2`; sudo for `agent`; `/etc/machine-id` and the SSH host keys differ from the
  builder's;
- every `bin/` entry that the Codex package's `codex-package.json` names, such as 0.169.1's
  `bin/codex-exec-server`, is an executable file in the installed package;
- `codex-code-mode-host --help` runs next to the real `codex`; `claude mcp get lean-lsp`, asked
  from the agent's home, reports Connected (in a folder that isn't trusted, such as `/`, where
  these scripts run, Claude Code 2.1.358 doesn't start the server and says `Not checked`); both
  instruction files exist; `latexmk -pdf`
  builds the smoke file (amsart, tikz-cd, xy, biblatex, cleveref); `lake env lean` runs the
  Mathlib smoke file from `~/lean/workspace`; `comparator-run` accepts the smoke challenge; and
  `python3`, `lean`, `lake`, `latexmk` and `comparator-run` resolve on the services' `PATH`;
- a new project's first `lake build` (`lean-project`'s template, which imports `Mathlib.Tactic`)
  succeeds with no network at all, in a network namespace of its own (`unshare --net`), and
  leaves `~/.cache/mathlib` as it was: nothing is fetched, and Mathlib's cache isn't run (#997;
  `build.sh` wants the directory gone, `--smoke` lets an older image keep its own; timed);
- with Magma, `magma -b` prints 4 (above); with Sage, `sage -c 'print(EllipticCurve("11a1").rank())'`
  prints 0;
- every tool of `files/tools.toml`, each with its small computation (59 tools with Magma and
  Sage). `--smoke` runs them again on the fresh instance and requires the versions the manifest
  records;
- at the end of the build, no trust store it installed holds a root that
  `files/bin/trust_stores.py` lists (emSign ECC Root CA - G3, #671): `/etc/ssl/certs`, checked
  also right after the system packages, and the certifi of `~/venv`, `/opt/certbot` and the uv
  tools (`lean-lsp-mcp`, zab); with Sage, in both of miniforge's environments, `ssl/cacert.pem`
  and the bundles that its certifi and pip's vendored certifi return (by its build, conda-forge's
  certifi returns that `ssl/cacert.pem` or ships its own; #816); and a uv-managed CPython's
  unpacked files, if one was installed (not the pip wheel it bundles for `ensurepip`, a zip the
  check doesn't open). Its report, in the build's log, gives each certifi's version, and names
  each file of a directory it read without finding a certificate;
- the managed settings set `CLAUDE_CODE_CERT_STORE=system`, and `agent` reads a certificate
  from `/etc/ssl/certs/ca-certificates.crt` and finds hashed ones beside it: with the store
  empty or unreadable, Claude Code would fall back to its bundled roots (#882);
- neither `SSL_CERT_FILE` nor `CODEX_CA_CERTIFICATE` is set for `agent`
  (`files/bin/ca_env.py`, #882): either adds roots to the system store's. With either, Codex
  0.157.1's HTTPS client also trusted reqwest's built-in roots, G3 among them (probed for #859;
  its WebSocket client took the system store and the file only). With either, the HTTPS clients
  of 0.169.1, the pin from v0.2.22 to v0.2.25, and of 0.177.3, the pin from v0.2.26 to v0.2.28,
  add roots of their own (DECISIONS' verification log: #1328's T1 and T2 row of 2026-12-07,
  #1532's row of 2026-12-24), built into their binaries, in which none of G3's forms searched was
  found (#859's row of 2026-12-07, #1517's G3 row of 2026-12-12), nor in 0.180.0's, the pin since
  (#1939's G3 row of 2026-12-27; its connections weren't probed). It reads the login shell
  (`bash -lic`, as an SSH session starts it), the user manager's environment, which
  zab.service inherits, and zab.service's own `Environment=` (none on the image: `zab service
  install` writes it, and the same lines for `codex-app-server.service`). It doesn't read
  `~/.pam_environment` or the `env` of Claude Code's settings. The report names each variable
  set and where, never its value; a place it can't read fails it;
- at the end of the build, `uv` and `uvx` are step 4's pin, 0.13.7, the admin server's too,
  whose built-in roots lack that root (#816): `!rollout` installs the bridge through it. Step 4
  places the pin at every run, from the release's tarball checked against its SHA-256 (#1413).
