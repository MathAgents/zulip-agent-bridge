#!/usr/bin/env bash
# Build the workshop AMI on a fresh Ubuntu 24.04 (amd64) builder instance.
# workshop/ami/README.md. `workshop/ami/build_ami.py` copies this script (and the files named
# by the knobs below) to the builder and runs it as `ubuntu` (with sudo); it can also be run by
# hand. It is idempotent, non-interactive and ends with the smoke test (README.md). Nothing here
# handles agent credentials: participants log in to both agents themselves on their own VM
# (SPEC §9.1), and the VMs carry no IAM role (workshop/aws/README.md, "The VMs"; IMDSv2 only).
#
# Knobs (environment variables):
#   CODEX_VERSION     Codex CLI release to install            (default 0.180.0, src/zab/pins.py, SPEC §8.3)
#   CODEX_PKG_SHA256  sha256 of that release's package; required with any other CODEX_VERSION
#                     (default 0.180.0's, pinned below; build_ami.py passes --codex-sha256)
#   CLAUDE_VERSION    Claude Code version to install          (default 2.1.358, src/zab/pins.py)
#   CLAUDE_SHA256     sha256 of that version's linux-x64 binary, which the download and the
#                     installed one must match; required with any other CLAUDE_VERSION (default
#                     2.1.358's, src/zab/pins.py's CLAUDE_SHA256; build_ami.py passes --claude-sha256)
#   ZAB_TAG           zab git tag to install with uv; required without ZAB_WHEEL (DECISIONS D16)
#   ZAB_WHEEL         path to a zab wheel copied to the builder; used instead of the git URL by
#                     a private deployment, built from the tag
#   ZAB_REPO          the repository ZAB_TAG is installed from, an https:// or ssh:// URL
#                     (default the public one, https://github.com/MathAgents/zulip-agent-bridge,
#                     aws_common.ZAB_REPO_URL; build_ami.py passes --zab-repo)
#   PARI_VERSION      PARI/GP release built from source       (default 2.17.4; sha256 pinned below)
#   MAGMA_TARBALL     tarball of a Magma installation tree (the `/opt/magma` layout: magma.exe,
#                     the `magma` driver script, libs/, package/, doc/, InternalHelp/); installed
#                     to /usr/local/magma. Optional: without it Magma is skipped.
#   MAGMA_PASSFILE    Magma's licence file (installed as /usr/local/magma/magmapassfile).
#                     Required with MAGMA_TARBALL.
#   MAGMA_LICENCE_SETUP  the deployer's script for whatever host-specific setup Magma's licence
#                     needs, an executable with a `#!` line (installed as
#                     /usr/local/sbin/magma-licence-setup, run as root at every boot by
#                     magma-licence.service). Optional, with MAGMA_TARBALL; never read here.
#   WITH_SAGE=1       also install SageMath through conda (adds ~10-20 min)
#   SAGE_VERSION      conda-forge sage version                (default 10.9, with SAGE_PYTHON 3.12)
#   LMFDB_MCP_URL     the LMFDB MCP server                    (default https://mcp.lmfdb.org/mcp)
#   M2_DEBS           the pinned Macaulay2 packages and their sources (a tarball, as build_ami.py
#                     copies it, or a directory): the files files/apt/macaulay2-debs.sha256 lists,
#                     from their release (README.md, "Macaulay2's packages"). Required.
#   PARI_DATA         PARI's data packages from their release (a tarball, as build_ami.py copies
#                     it, or a directory): used where each matches its pinned sha256 below,
#                     PARI's site otherwise (README.md, "PARI's data packages"). Optional.
#   AMI_FILES         workshop/ami/files (a directory, or a tarball of it, as build_ami.py copies
#                     it): the agents' instruction file, the smoke-test sources, the comparator
#                     wrapper. Default: the files/ directory next to this script.
#   LEAN_LSP_MCP_VERSION  lean-lsp-mcp from PyPI               (default 0.31.0)
#   IMAGE_NAME        the image's name in /etc/zab/tools.json (build_ami.py passes --name)
# Never commit the Magma files: build_ami.py copies them from the build's machine, for the build only.
set -euo pipefail
umask 022  # agent reads what this script downloads and unpacks, under a stricter umask too (#1413)

CODEX_VERSION="${CODEX_VERSION:-0.180.0}"   # src/zab/pins.py's, which a test checks (SPEC §8.3)
CLAUDE_VERSION="${CLAUDE_VERSION:-2.1.358}"
CLAUDE_SHA256="${CLAUDE_SHA256:-b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5}"
ZAB_TAG="${ZAB_TAG:-}"
ZAB_WHEEL="${ZAB_WHEEL:-}"
ZAB_REPO="${ZAB_REPO:-https://github.com/MathAgents/zulip-agent-bridge}"
PARI_VERSION="${PARI_VERSION:-2.17.4}"
MAGMA_TARBALL="${MAGMA_TARBALL:-}"
MAGMA_PASSFILE="${MAGMA_PASSFILE:-}"
MAGMA_LICENCE_SETUP="${MAGMA_LICENCE_SETUP:-}"
M2_DEBS="${M2_DEBS:-}"
PARI_DATA="${PARI_DATA:-}"
SAGE_VERSION="${SAGE_VERSION:-10.9}"
SAGE_PYTHON="${SAGE_PYTHON:-3.12}"
LMFDB_MCP_URL="${LMFDB_MCP_URL:-https://mcp.lmfdb.org/mcp}"
AMI_FILES="${AMI_FILES:-$(dirname "$(realpath "$0")")/files}"
LEAN_LSP_MCP_VERSION="${LEAN_LSP_MCP_VERSION:-0.31.0}"
# AMI v3 (Drew, Sun 20:20 on #36): Julia from the official tarball (sha256 from
# julialang-s3.julialang.org/bin/versions.json), the newest release line Oscar's CI tests (1.10,
# 1.12; 1.13 only as nightly at Oscar v1.8.2), and Oscar from the committed, pinned Manifest.
JULIA_VERSION="${JULIA_VERSION:-1.12.7}"
JULIA_SHA256="${JULIA_SHA256:-4e7e9e776634d24835250de67cde39b0d4af15bc432eb20697e6be6c28ea69e8}"
OSCAR_VERSION="${OSCAR_VERSION:-1.8.2}"
# certbot for Let's Encrypt IP address certificates (refserve, rc6): --ip-address since 5.3.0,
# webroot since 5.4.0; pinned with hashes in files/certbot-requirements.txt (uv pip compile).
CERTBOT_VERSION="${CERTBOT_VERSION:-5.8.0}"
# The image's name for /etc/zab/tools.json (issue #474).
IMAGE_NAME="${IMAGE_NAME:-unnamed}"
AGENT=agent
AGENT_HOME=/home/$AGENT

# PARI/GP source and data packages from https://pari.math.u-bordeaux.fr/pub/pari/ (sha256 recorded
# on 2026-10-02 from the downloaded files; docs/DECISIONS.md), the source from Debian's archive
# where that site gives no copy with the sha256 (step 3; #1789). The data packages are the ones the
# Ubuntu pari-* packages used to supply: elldata (Cremona's tables), galdata (polgalois in degree
# 8-11), seadata (SEA point counting), galpol (galoisgetpol) and nflistdata (nflist).
# Their names carry no version (packages/<name>.tgz): a new upload replaces the file, and the
# replaced one is kept, if at all, under a name not known beforehand (packages/old/
# elldata-500000.tgz, replaced in 2021; packages/nflistdata-old.tgz, replaced in 2022), so the
# pinned sha256 then stops the build. So the build takes them from a release of their own,
# PARI_DATA (step 3; README.md, "PARI's data packages"; #945), and PARI's site is the fallback.
PARI_SHA256="02651d99c391007d384b3fadbc20abc6916b77036f9e496c99e9ce8688ca4b53"
declare -A PARI_DATA_SHA256=(
  [elldata]="dd551e64932d4ab27b3f2b2d1da871c2353672fc1a74705c52e3c0de84bd0cf6"
  [galdata]="b7c1650099b24a20bdade47a85a928351c586287f0d4c73933313873e63290dd"
  [seadata]="c9282a525ea3f92c1f9c6c69e37ac5a87b48fb9ccd943cfd7c881a3851195833"
  [galpol]="562af28316ee335ee38c1172c2d5ecccb79f55c368fb9f2c6f40fc0f416bb01b"
  [nflistdata]="2c19a3e02afd3bba2af3071a7faa80924a75b00bb9713286c886b7fb460944bc"
)
PARI_URL="https://pari.math.u-bordeaux.fr/pub/pari"
# The Codex release package of rust-v0.180.0, its sha256 in src/zab/pins.py (0.177.3 and 0.169.1
# before it; 0.157.1, checked on 2026-10-03). In 0.157.1 its
# bin/codex is byte-identical to the plain codex-x86_64-unknown-linux-musl binary v1 installed;
# the package adds bin/codex-code-mode-host, which 0.157.1 runs every tool call through
# (feature code_mode_host, stable and on by default) and without which no shell command runs
# (AMI v1, PM on #36), plus codex-path/rg and codex-resources/bwrap. Another release's package
# comes with its own hash, CODEX_PKG_SHA256 (build_ami.py --codex-sha256).
CODEX_PKG_SHA256="${CODEX_PKG_SHA256:-2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7baaf33dc10b70cb2}"

log() { printf '\n==> %s\n' "$*"; }
magma_layout() {  # tarball → "nested" (one top-level directory holding magma.exe) or "flat"
  # The whole listing is consumed first: `tar -tzf … | head -n1` would hit SIGPIPE on a large
  # archive and, under pipefail, abort the build (codex round 1 on PR #56).
  local listing top
  listing=$(mktemp)
  tar -tzf "$1" > "$listing"
  top=$(head -n1 "$listing" | cut -d/ -f1)
  if [ -n "$top" ] && grep -qxF "$top/magma.exe" "$listing"; then echo nested; else echo flat; fi
  rm -f "$listing"
}
codex_members() {  # Codex package tarball → the members step 5 extracts, one per line
  # The core ones, which tar then requires, and the package's other bin/ members: those its
  # codex-package.json names (0.169.1's "execServer", bin/codex-exec-server, without which
  # OpenAI's installer counts the package incomplete) and bin/codex-exec-server itself, each
  # where the archive has it (0.157.1 has neither). Returns non-zero on an unreadable listing or
  # manifest: it runs in a command substitution, where set -e doesn't reach.
  local listing names m
  listing=$(mktemp)
  tar -tzf "$1" > "$listing" || { rm -f "$listing"; return 1; }  # read whole first (magma_layout)
  names=$(tar -xzOf "$1" codex-package.json | jq -r '.. | strings | select(startswith("bin/"))') \
    || { rm -f "$listing"; return 1; }
  printf '%s\n' bin/codex bin/codex-code-mode-host codex-package.json codex-path codex-resources
  while IFS= read -r m; do
    case "$m" in bin/codex | bin/codex-code-mode-host) continue ;; esac
    if [[ "$m" =~ ^bin/[A-Za-z0-9._-]+$ ]] && grep -qxF "$m" "$listing"; then echo "$m"; fi
  done < <(printf '%s\n' bin/codex-exec-server "$names" | sort -u)
  rm -f "$listing"
}
as_agent() { sudo -u "$AGENT" -H env HOME="$AGENT_HOME" PATH="$AGENT_HOME/.local/bin:$PATH" "$@"; }
# fetch_checked SHA256 DEST URL...: DEST from the first URL whose file has the SHA-256, unless it is
# there already; exit 1 when none has (#1789). Each URL gets six tries, 10 s apart, whatever the
# error, a 404 too: the PARI mirror cut a 57 MB transfer short once (curl 18). A connection attempt
# ends after 20 s, so a URL on a host that doesn't answer costs 6 x 20 + 5 x 10 s, about 3 minutes
# (13 without the bound, on Dec 24). A transfer that stalls once connected isn't bounded. A wrong
# file isn't asked for again: the next URL is tried.
fetch_checked() {
  local sum=$1 dest=$2 url got
  shift 2
  if [ ! -f "$dest" ] || ! echo "$sum  $dest" | sha256sum --check --status; then
    for url in "$@"; do
      curl -fsSL --retry 5 --retry-all-errors --retry-delay 10 --connect-timeout 20 \
        "$url" -o "$dest" || continue
      if echo "$sum  $dest" | sha256sum --check --status; then break; fi
      got=$(sha256sum 2>/dev/null <"$dest") || got=none
      echo "$url: another file, SHA-256 ${got%% *}, expected $sum" >&2
    done
  fi
  if ! echo "$sum  $dest" | sha256sum --check --status; then  # both digests named (#1413)
    got=$(sha256sum 2>/dev/null <"$dest") || got=none
    echo "checksum mismatch or download failed: $*: SHA-256 ${got%% *}, expected $sum" >&2
    exit 1
  fi
}

# Every download of this script, and every tree it unpacks or builds in, goes under one directory,
# which goes when the script ends, also where a step fails: none is left on a kept builder, or on
# the image of a later run there (#1413). The trap keeps the script's exit status; the chmod is
# for Go's module cache, which is read-only.
SCRATCH=$(mktemp -d /tmp/zab-build.XXXXXX)
trap 'chmod -R u+w -- "$SCRATCH" 2>/dev/null || :; rm -rf -- "$SCRATCH" || :' EXIT
chmod 0755 "$SCRATCH"  # agent and apt's _apt read files below it

if [ "$(id -u)" -eq 0 ]; then
  echo "run this as ubuntu (it uses sudo), not as root" >&2
  exit 1
fi
if ! grep -q 'VERSION_ID="24.04"' /etc/os-release; then
  echo "expected Ubuntu 24.04; refusing to continue" >&2
  exit 1
fi
if [ -z "$ZAB_WHEEL" ] && [ -z "$ZAB_TAG" ]; then
  echo "ZAB_TAG is required without ZAB_WHEEL: the release to install from $ZAB_REPO" >&2
  exit 1
fi
# Step 6 puts CLAUDE_VERSION in a URL and in paths it removes beside (#1413)
if ! [[ "$CLAUDE_VERSION" =~ ^[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}$ ]] \
  || ! [[ "$CLAUDE_SHA256" =~ ^[0-9a-f]{64}$ ]]; then
  echo "CLAUDE_VERSION must be a version X.Y.Z and CLAUDE_SHA256 a sha256 (step 6)" >&2
  exit 1
fi
if [ -n "$MAGMA_TARBALL" ] && [ -z "$MAGMA_PASSFILE" ]; then
  echo "MAGMA_TARBALL needs MAGMA_PASSFILE too" >&2
  exit 1
fi
if [ -z "$M2_DEBS" ] || ! [ -e "$M2_DEBS" ]; then
  echo "M2_DEBS: no Macaulay2 packages at '$M2_DEBS'; build_ami.py fetches them from their" \
    "release (README.md, \"Macaulay2's packages\")" >&2
  exit 1
fi
if [ -n "$PARI_DATA" ] && ! [ -e "$PARI_DATA" ]; then  # a mistyped one, not a quiet fallback
  echo "PARI_DATA: nothing at '$PARI_DATA' (README.md, \"PARI's data packages\")" >&2
  exit 1
fi
if [ -n "$MAGMA_LICENCE_SETUP" ] && [ -z "$MAGMA_TARBALL" ]; then
  echo "MAGMA_LICENCE_SETUP is for Magma: it needs MAGMA_TARBALL and MAGMA_PASSFILE" >&2
  exit 1
fi
# Work from a directory every user can read. uv, run as agent below, looks for uv.toml in the
# working directory and its parents and aborts on an unreadable one, such as /home/ubuntu (0750
# on 24.04), where `ssh ubuntu@builder 'bash build.sh'` starts.
for var in ZAB_WHEEL MAGMA_TARBALL MAGMA_PASSFILE MAGMA_LICENCE_SETUP M2_DEBS PARI_DATA AMI_FILES; do
  if [ -n "${!var}" ]; then printf -v "$var" '%s' "$(realpath -- "${!var}")"; fi
done
cd /
# The files to install, as a directory every user can read (agent reads the smoke sources).
FILES=/usr/local/share/workshop
if [ -d "$AMI_FILES" ]; then
  sudo install -d -m 0755 "$FILES"
  sudo cp -r "$AMI_FILES"/. "$FILES"/
elif [ -f "$AMI_FILES" ]; then
  sudo install -d -m 0755 "$FILES"
  sudo tar -xzf "$AMI_FILES" -C "$FILES"
else
  echo "AMI_FILES: no directory or tarball at $AMI_FILES" >&2
  exit 1
fi
sudo chown -R root:root "$FILES"
sudo chmod -R a+rX,go-w "$FILES"

# --- 1. system packages (README.md, "What the image holds") ----------------------------------
log "apt packages"
# A fresh instance may still be running cloud-init's own package steps: wait for it, then let
# apt wait for the dpkg lock instead of failing on it, and retry the index update (mirrors do
# time out). sudo resets the environment, so DEBIAN_FRONTEND is passed through `env`.
cloud-init status --wait >/dev/null 2>&1 || true
APT="sudo env DEBIAN_FRONTEND=noninteractive apt-get -q -o DPkg::Lock::Timeout=600"
apt_update() {
  local attempt
  for attempt in 1 2 3; do
    if $APT update; then return 0; fi
    [ "$attempt" -lt 3 ] || { echo "apt-get update failed three times" >&2; exit 1; }
    sleep 15
  done
}
# No documentation from the packages installed from here on (#997; README.md, "The image's
# footprint"): dpkg leaves /usr/share/doc out, but for each package's copyright file and
# Macaulay2's tree, from whose dumps the macaulay2 package's postinst builds `help`'s databases
# (checked in step 1d). Debian policy keeps what a program needs out of /usr/share/doc (§12.3),
# and a scan of every package these steps install found nothing else there that one reads
# (DECISIONS, 2026-11-08). The file stays on the image, for what an agent installs later too.
sudo install -d -m 0755 /etc/dpkg/dpkg.cfg.d
printf '%s\n' '# zab workshop image: no package documentation (workshop/ami/build.sh, #997)' \
  'path-exclude=/usr/share/doc/*' 'path-include=/usr/share/doc/*/copyright' \
  'path-include=/usr/share/doc/Macaulay2/*' | sudo tee /etc/dpkg/dpkg.cfg.d/zab-no-doc >/dev/null
apt_update
# python3-dev: cypari2 ships manylinux wheels for CPython 3.12 (checked on PyPI, 2.2.4), but if
# pip ever falls back to the sdist it compiles against the Python headers and the PARI built
# into /usr/local in step 3. libgmp-dev and libreadline-dev are what that PARI build needs. The GAP
# data packages are only Recommends of gap, which --no-install-recommends would drop: without
# them SmallGroup and friends fail. They are listed explicitly instead.
$APT install -y --no-install-recommends \
  build-essential git python3 python3-dev python3-venv pipx tmux screen htop ripgrep jq unzip \
  curl ssh-import-id libgmp-dev libreadline-dev libflint-dev gap ca-certificates \
  gap-doc gap-dev gap-transgrp gap-primgrp gap-smallgrp gap-autpgrp gap-alnuth \
  gap-character-tables gap-factint gap-fga gap-laguna gap-polycyclic gap-table-of-marks
# Ubuntu's pari-gp (2.15.4) stays installed: gap-alnuth depends on it, and purging it took
# Alnuth away (codex review on #56). It lives at /usr/bin/gp; the gp on PATH is the 2.17.4 built
# into /usr/local in step 3, which comes first (the smoke test checks both). The apt data
# packages are not installed (no Recommends), the 2.17.4 data goes to /usr/local/share/pari.
$APT autoremove -y
# pari-gp's conffile /etc/gprc (`colors = lightbg`, `lines = 40`) is read by every gp, the 2.17.4
# one included, and makes piped results come back colour-coded and cut off at 40 lines with
# `[+++]` (PM review on #60). Delete it; dpkg keeps a deleted conffile deleted on upgrades.
sudo rm -f /etc/gprc
# The system's trust store holds none of the roots files/bin/trust_stores.py lists (#671).
# Installing ca-certificates above upgrades it to the archive's newest: 20260816ubuntu0.24.04.1
# (USN-8944-1) dropped emSign ECC Root CA - G3. Checked here, before the long steps, and again by
# the smoke test, with every Python environment's certifi.
/usr/bin/python3 -I "$FILES/bin/trust_stores.py" /etc/ssl/certs \
  || { echo "/etc/ssl/certs holds a distrusted root: is ca-certificates the newest?" >&2; exit 1; }

# --- 1b. LaTeX (PM's AMI v2 list, item 1) -----------------------------------------------------
# TeX Live 2023 from noble. The PM's list, plus babel for European, French and German papers,
# pstricks, the plain-generic macros, latexindent/texcount (extra-utils) and pygments for
# minted: 271 packages, about 3.3 GB installed with --no-install-recommends, against 7.95 GB for
# texlive-full (2.5 GB of it documentation; apt-cache on noble, 2026-10-03). Coverage checked
# by package: amsart (latex-base), tikz-cd, xy, pgfplots (pictures), cleveref, thmtools,
# enumitem (latex-extra), biblatex (bibtex-extra) with biber 2.19, stmaryrd and quiver.sty
# (science), mathrsfs, mathtools, microtype (latex-recommended). The agent user has
# passwordless sudo, so a missing package is one `apt install` away.
log "TeX Live"
$APT install -y --no-install-recommends \
  texlive-latex-base texlive-latex-recommended texlive-latex-extra texlive-science \
  texlive-pictures texlive-publishers texlive-bibtex-extra texlive-fonts-recommended \
  texlive-fonts-extra cm-super texlive-luatex texlive-xetex biber latexmk chktex latexdiff \
  texlive-lang-european texlive-lang-french texlive-lang-german texlive-pstricks \
  texlive-plain-generic texlive-extra-utils python3-pygments

# --- 1c. the wider stack from noble (issue #474) -------------------------------------------
# Drew, Oct 18 (the software-stack proposal's two tiers, for SLmath and Harvard): Singular,
# polymake and Maxima on PATH; R 4.3 with the recommended packages, r-base-dev for
# install.packages(), tidyverse, data.table, rmarkdown, knitr and the Jupyter kernel (Debian's
# r-cran-* builds: nothing is compiled from CRAN); Octave 8.4; the figure and PDF tools; z3,
# CaDiCaL and pandoc; and the programs Macaulay2 calls (its Recommends, which
# --no-install-recommends drops; noble's are the ones the PPA builds against). bison builds
# atlas (step 3b). All from noble's archive, like the TeX Live above.
log "the wider stack (apt)"
$APT install -y --no-install-recommends \
  singular polymake maxima maxima-share r-base-core r-base-dev r-recommended r-cran-tidyverse \
  r-cran-data.table r-cran-rmarkdown r-cran-knitr r-cran-irkernel octave graphviz gnuplot-nox \
  imagemagick poppler-utils librsvg2-bin ghostscript z3 cadical pandoc 4ti2 lrslib nauty \
  normaliz topcom coinor-csdp cohomcalg bison gpg

# --- 1d. Macaulay2 from its official PPA's pinned packages (issues #474, #945) ------------
# noble's macaulay2 is 1.22; the Macaulay2 team's PPA (ppa:macaulay2/macaulay2, their
# documented route for Ubuntu) builds the current release for noble, with newer gfan and msolve.
# The PPA keeps only its newest upload, and Launchpad stops serving a snapshot of it about 16
# days after the PPA publishes again (#945, DECISIONS' verification log), so neither is a source
# a rebuild months later can use. The five packages and the source packages they were built
# from live in a GitHub release instead, each pinned by its SHA-256 in
# files/apt/macaulay2-debs.sha256: build_ami.py fetches them with the deployer's gh, checks
# them, and copies them here as M2_DEBS (README.md, "Macaulay2's packages", also for a build by
# hand). They are checked again here and installed as files, their dependencies from noble, and
# held at the end (step 14). This step writes no apt source for the PPA, so a VM's `apt-get
# update` never depends on Launchpad, and noble's own macaulay2, gfan and msolve are older.
# The source packages go to /usr/src/macaulay2-ppa: the image carries the source of the GPL
# programs it adds. To move to a newer Macaulay2: m2_debs.py capture, a new release, and the
# manifest and the three versions below, with their test (tests/workshop/test_ami_stack.py), in
# a PR (README.md).
M2_VERSION=1.26.06+ds-5~ubuntu24.04.1        # macaulay2, macaulay2-common
M2_GFAN_VERSION=0.8~beta-2~ubuntu24.04.1
M2_MSOLVE_VERSION=0.9.4-2ppa2~ubuntu24.04.1  # msolve, libmsolve3
log "Macaulay2 $M2_VERSION (the pinned packages in $M2_DEBS)"
m2=$(mktemp -d -p "$SCRATCH" m2-debs.XXXXXX)
if [ -d "$M2_DEBS" ]; then cp -- "$M2_DEBS"/* "$m2"/; else tar -xf "$M2_DEBS" -C "$m2"; fi
chmod -R a+rX "$m2"  # apt reads a local .deb as _apt
if ! bad=$(cd "$m2" && sha256sum --check --strict --quiet "$FILES/apt/macaulay2-debs.sha256" 2>&1); then
  echo "the Macaulay2 packages in $M2_DEBS don't match files/apt/macaulay2-debs.sha256:" >&2
  echo "$bad" >&2
  echo "fetch them again from their release: build_ami.py does it (README.md, \"Macaulay2's packages\")" >&2
  exit 1
fi
m2_install=("macaulay2_${M2_VERSION}_amd64.deb" "macaulay2-common_${M2_VERSION}_all.deb"
  "gfan_${M2_GFAN_VERSION}_amd64.deb" "msolve_${M2_MSOLVE_VERSION}_amd64.deb"
  "libmsolve3_${M2_MSOLVE_VERSION}_amd64.deb")
# Only what the manifest checked is installed (review of #950); no `grep -q` in a pipe, whose
# early exit would make its writer's SIGPIPE fail the build under pipefail.
m2_listed=" $(cut -d' ' -f3 "$FILES/apt/macaulay2-debs.sha256" | tr '\n' ' ') "
for deb in "${m2_install[@]}"; do
  case $m2_listed in
    *" $deb "*) ;;
    *) echo "$deb isn't in files/apt/macaulay2-debs.sha256: the versions and it disagree" >&2; exit 1 ;;
  esac
done
$APT install -y --no-install-recommends "${m2_install[@]/#/$m2/}"  # held in step 14
# macaulay2's postinst loads each package's documentation dump, under /usr/share/doc/Macaulay2,
# into the database `help` reads; without the dumps it builds none and says nothing (#997)
sudo test -s /usr/lib/x86_64-linux-gnu/Macaulay2/Macaulay2Doc/cache/rawdocumentation-dcba-8.db \
  || { echo "Macaulay2's help database is missing: did dpkg leave /usr/share/doc/Macaulay2 out?" >&2; exit 1; }
sudo install -d -m 0755 /usr/src/macaulay2-ppa
while read -r _sum name; do
  case $name in *.deb) ;; *) sudo install -m 0644 "$m2/$name" /usr/src/macaulay2-ppa/ ;; esac
done < "$FILES/apt/macaulay2-debs.sha256"
grep -v '\.deb$' "$FILES/apt/macaulay2-debs.sha256" > "$m2/SHA256SUMS"  # the sources' lines only
sudo install -m 0644 "$m2/SHA256SUMS" /usr/src/macaulay2-ppa/SHA256SUMS
rm -rf "$m2"

# --- 2. the participant's user -----------------------------------------------------------------
log "user $AGENT"
if ! id "$AGENT" >/dev/null 2>&1; then
  sudo adduser --disabled-password --gecos "workshop participant" "$AGENT"
fi
printf '%s ALL=(ALL) NOPASSWD:ALL\n' "$AGENT" | sudo tee /etc/sudoers.d/$AGENT >/dev/null
sudo chmod 0440 /etc/sudoers.d/$AGENT
sudo visudo -cf /etc/sudoers.d/$AGENT
sudo loginctl enable-linger "$AGENT"
# Every intermediate directory is named explicitly: `install -d` applies -o/-g/-m only to the
# directories it is given and creates missing parents with root's defaults, which would leave
# ~agent/.local root-owned and break the uv and Claude installs run as agent.
sudo install -d -o "$AGENT" -g "$AGENT" -m 0755 "$AGENT_HOME/work" "$AGENT_HOME/.local" \
  "$AGENT_HOME/.local/bin" "$AGENT_HOME/.config" "$AGENT_HOME/.codex"
sudo install -d -o "$AGENT" -g "$AGENT" -m 0700 "$AGENT_HOME/.ssh"
# No GitHub SSH key is imported at first boot (README.md, "First boot"): participants get no SSH.

# --- 3. PARI/GP from source, with the data packages -------------------------------------------
# Built before the Python environment, so that a cypari2 source build (if pip ever falls back
# to the sdist; codex round 7 on PR #56) finds this PARI's headers and library in /usr/local.
# The gp on PATH, /usr/local/bin/gp, with GMP and readline, ahead of Ubuntu's 2.15.4 at
# /usr/bin/gp, which stays for Alnuth (step 1); the data packages
# go to /usr/local/share/pari/<name>/ (the tarballs unpack as data/<name>/).
log "PARI/GP $PARI_VERSION from source"
if ! [ -x /usr/local/bin/gp ] || [ "$(/usr/local/bin/gp --version-short 2>/dev/null)" != "$PARI_VERSION" ]; then
  src=$(mktemp -d -p "$SCRATCH" pari-src.XXXXXX)
  # A current release sits in unix/; a superseded one moves to OLD/<major.minor>/, beside unix/
  # (2.17.0 to 2.17.2 are in OLD/2.17/; there is no unix/OLD/, #945). fetch_checked retries the
  # first URL's 404 for about a minute before it tries the second. The third is Debian's copy of
  # the release's own tarball, the same bytes (its sha256 compared on Dec 24), for when PARI's
  # site is down, which costs about 6 minutes first (#1789). Debian's pool drops a version once
  # no suite has it; the fourth is the pool as it was on the date in the URL, which
  # snapshot.debian.org keeps. A new PARI_VERSION needs a date when Debian had it.
  fetch_checked "$PARI_SHA256" "$src/pari-$PARI_VERSION.tar.gz" \
    "$PARI_URL/unix/pari-$PARI_VERSION.tar.gz" "$PARI_URL/OLD/${PARI_VERSION%.*}/pari-$PARI_VERSION.tar.gz" \
    "https://deb.debian.org/debian/pool/main/p/pari/pari_$PARI_VERSION.orig.tar.gz" \
    "https://snapshot.debian.org/archive/debian/20261224T000000Z/pool/main/p/pari/pari_$PARI_VERSION.orig.tar.gz"
  tar -xzf "$src/pari-$PARI_VERSION.tar.gz" -C "$src"
  ( cd "$src/pari-$PARI_VERSION" \
    && ./Configure --prefix=/usr/local --with-gmp --with-readline >/dev/null \
    && make -j"$(nproc)" gp >/dev/null \
    && sudo make install-nodata >/dev/null )  # not `install`: that also builds the TeX docs
  rm -rf "$src"
fi
sudo ldconfig
sudo install -d -m 0755 /usr/local/share/pari
# The release's copy of each package (PARI_DATA, #945) goes where fetch_checked looks first: it
# downloads from PARI's site only if the copy is missing or isn't the pinned one.
# A directory is read in place, package by package: a glob there would pass a literal `*.tgz` to
# cp when it holds none, and fail the build before the fallback (Codex round 1 on #952).
pari_data=""
if [ -d "$PARI_DATA" ]; then
  pari_data=$PARI_DATA
elif [ -n "$PARI_DATA" ]; then
  pari_data=$(mktemp -d -p "$SCRATCH" pari-data.XXXXXX)
  tar -xf "$PARI_DATA" -C "$pari_data"
fi
for name in "${!PARI_DATA_SHA256[@]}"; do
  if [ ! -d "/usr/local/share/pari/$name" ]; then
    if [ -n "$pari_data" ] && [ -f "$pari_data/$name.tgz" ]; then
      cp -- "$pari_data/$name.tgz" "$SCRATCH/$name.tgz"
    fi
    fetch_checked "${PARI_DATA_SHA256[$name]}" "$SCRATCH/$name.tgz" "$PARI_URL/packages/$name.tgz"
    sudo tar -xzf "$SCRATCH/$name.tgz" -C /usr/local/share/pari --strip-components=1
    rm -f "$SCRATCH/$name.tgz"
  fi
done
[ -z "$pari_data" ] || [ "$pari_data" = "$PARI_DATA" ] || rm -rf "$pari_data"  # the tar's only

# --- 3b. atlas, the Atlas of Lie Groups and Representations software (issue #474) ---------
# Built from source as its INSTALL file describes for a system-wide installation (liegroups.org
# names no other route for Linux): optimized, the binaries, messages/ and atlas-scripts/ in
# /usr/local/atlas, and /usr/local/bin/atlas the script `make install` writes, which runs it with
# `--path=/usr/local/atlas/atlas-scripts all.at` (the whole library). No release has been
# tagged since 1.0 (2017); the project's `latest` branch carries its releases into master, and
# its commit 0416c2a of Oct 13, 2026 set the version to 2.0 (2.1 for the axis language). GitHub's
# archive of that commit, checked against its sha256 (two downloads, Oct 18, identical).
ATLAS_COMMIT=0416c2a2c02b8448376ddf3744e340730a5172d4
ATLAS_SHA256=07508ed9710702c6024eb5b3789d6ee9527307133e0945bbf5d6e83229d77914
log "atlas ${ATLAS_COMMIT:0:7}"
if ! [ -x /usr/local/atlas/atlas ] || [ "$(cat /usr/local/atlas/COMMIT 2>/dev/null)" != "$ATLAS_COMMIT" ]; then
  src=$(mktemp -d -p "$SCRATCH" atlas-src.XXXXXX)
  fetch_checked "$ATLAS_SHA256" "$src/atlas.tar.gz" \
    "https://github.com/jeffreyadams/atlasofliegroups/archive/$ATLAS_COMMIT.tar.gz"
  tar -xzf "$src/atlas.tar.gz" -C "$src"
  # INSTALLDIR at compile time too: the messages' directory is compiled into Fokko (INSTALL).
  ( cd "$src/atlasofliegroups-$ATLAS_COMMIT" \
    && make -j"$(nproc)" optimize=true INSTALLDIR=/usr/local/atlas >/dev/null \
    && sudo make install optimize=true INSTALLDIR=/usr/local/atlas BINDIR=/usr/local/bin >/dev/null )
  sudo chmod 0755 /usr/local/bin/atlas  # written under sudo's umask
  echo "$ATLAS_COMMIT" | sudo tee /usr/local/atlas/COMMIT >/dev/null
  rm -rf "$src"
fi

# --- 4. uv and the Python environment ---------------------------------------------------------
# The release's own tarball, checked against its SHA-256 before anything reads it (#1413), at the
# admin server's pin (deploy.sh's, and trust_fix_remote.py's for a VM; a test holds the three
# together). Until #1413 uv's unpinned installer was piped to `sh` as agent, who has passwordless
# sudo. With --no-modify-path that installer placed these two files here too, and otherwise only
# its receipt, ~/.config/uv/uv-receipt.json, which nothing but `uv self update` was seen to need:
# without it that command refuses (DECISIONS' verification log, #1413, 2026-12-22). Placed at
# every run: a rerun, or a builder from an older image (`--base-ami`), gets the pin whatever it
# had, and no uv found there is run to ask its version.
# Its built-in roots (#816), through which !rollout's `uv tool install --force` resolves the
# bridge's dependencies, unhashed, lack emSign ECC Root CA - G3 since 0.13.4 (GHSA-hq85-5cpj-mr62).
UV_VERSION=0.13.7
UV_SHA256=c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83
log "uv $UV_VERSION"
tmp=$(mktemp -d -p "$SCRATCH")
chmod 0755 "$tmp"
fetch_checked "$UV_SHA256" "$tmp/uv.tar.gz" \
  "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
tar -xzf "$tmp/uv.tar.gz" -C "$tmp" --strip-components=1 \
  uv-x86_64-unknown-linux-gnu/uv uv-x86_64-unknown-linux-gnu/uvx
as_agent /usr/bin/install -m 0755 -t "$AGENT_HOME/.local/bin" "$tmp/uv" "$tmp/uvx"
as_agent /usr/bin/rm -f "$AGENT_HOME/.config/uv/uv-receipt.json"  # an older image's installer's
rm -rf "$tmp"
log "python venv ~/venv"
# --allow-existing: current uv refuses an existing venv without it, and build.sh must rerun
# (review on #481).
as_agent "$AGENT_HOME/.local/bin/uv" venv --python 3.12 -q --allow-existing "$AGENT_HOME/venv"
# Every package pinned with its hashes (files/venv-requirements.in says how it was compiled;
# issue #474): numpy, sympy, matplotlib, jupyter, cypari2, and the wider stack's numerics,
# statistics, optimization and topology. 150 packages, about 1.3 GB. Only PyX, SnapPy's pure
# Python figure library, comes as a source distribution; --require-hashes doesn't cover what
# building it fetches, so its build backend is hash-pinned through --build-constraints.
as_agent "$AGENT_HOME/.local/bin/uv" pip install -q --python "$AGENT_HOME/venv/bin/python" \
  --require-hashes -r "$FILES/venv-requirements.txt" \
  --build-constraints "$FILES/venv-build-constraints.txt"
# The R kernel for Jupyter (r-cran-irkernel, step 1c), registered for agent in
# ~/.local/share/jupyter/kernels/ir; installspec runs `jupyter kernelspec`, from the venv.
as_agent env PATH="$AGENT_HOME/venv/bin:$PATH" \
  Rscript -e 'IRkernel::installspec(name = "ir", displayname = "R")' >/dev/null
# Make the venv the default python for interactive shells (agents inherit it through the login shell).
as_agent bash -c 'grep -q "venv/bin/activate" ~/.bashrc || printf "\n# workshop python\n. ~/venv/bin/activate\nexport PATH=\$HOME/.local/bin:\$PATH\n" >> ~/.bashrc'

# --- 4b. lean-lsp-mcp (PM's AMI v2 list, item 3) --------------------------------------------
# Installed as a uv tool, so that nothing is downloaded when an agent starts it; it needs Python
# 3.10 or newer and finds the Lean project from the file paths it is given (no
# LEAN_PROJECT_PATH), so it works in the participants' own repositories too. Registered with
# both agents in steps 5 and 6.
log "lean-lsp-mcp $LEAN_LSP_MCP_VERSION"
# --exclude-newer bounds the unpinned transitive dependencies to what existed at the pin; certifi's
# is later, for 2026.10.23, without emSign ECC Root CA - G3 (#671), as in files/*-requirements.in.
as_agent "$AGENT_HOME/.local/bin/uv" tool install -q --force --exclude-newer 2026-10-04T00:00:00Z \
  --exclude-newer-package certifi=2026-10-24T00:00:00Z "lean-lsp-mcp==$LEAN_LSP_MCP_VERSION"

# --- 5. Codex CLI from the GitHub release package (SPEC §8.3) ---------------------------------
# The whole package goes to ~/.local/lib/codex-<version>, with ~/.local/bin/codex a symlink to
# its bin/codex. Codex canonicalizes its own path, recognises the package by bin/ next to
# codex-package.json, and finds codex-code-mode-host and bwrap there (codex-rs
# install-context/src/lib.rs at rust-v0.157.1). The members are named explicitly: v1 picked the
# binary with `find | head -n1` and shipped without the host (PM on #36). A newer release's other
# bin/ members, such as 0.169.1's codex-exec-server, come too (codex_members).
log "codex $CODEX_VERSION"
CODEX_URL="https://github.com/openai/codex/releases/download/rust-v${CODEX_VERSION}/codex-package-x86_64-unknown-linux-musl.tar.gz"
CODEX_DIR="$AGENT_HOME/.local/lib/codex-$CODEX_VERSION"
# The checked package is placed at every run, as step 4 places uv (#1413): no Codex found on a
# reused builder is run to ask its version, and none stays because it says the right one.
tmp=$(mktemp -d -p "$SCRATCH")
chmod 0755 "$tmp"
fetch_checked "$CODEX_PKG_SHA256" "$tmp/codex-package.tar.gz" "$CODEX_URL"
sudo install -d -o "$AGENT" -g "$AGENT" -m 0755 "$AGENT_HOME/.local/lib"
as_agent rm -rf "$CODEX_DIR"
as_agent mkdir "$CODEX_DIR"
codex_list=$(codex_members "$tmp/codex-package.tar.gz")  # a failure stops the build (set -e)
mapfile -t codex_files <<<"$codex_list"
as_agent tar -xzf "$tmp/codex-package.tar.gz" -C "$CODEX_DIR" "${codex_files[@]}"
as_agent ln -sfn "$CODEX_DIR/bin/codex" "$AGENT_HOME/.local/bin/codex"
# the hash the package was checked against, which build_ami.py's smoke test compares
printf '%s\n' "$CODEX_PKG_SHA256" | sudo -u "$AGENT" tee "$CODEX_DIR/codex-package.sha256" >/dev/null
rm -rf "$tmp"
# Codex config (README.md, "What the image holds"): approvals off, full access; the update
# check off (the VMs are pinned, a Codex upgrade needs a bridge release with the new pin,
# SPEC §8.3); the LMFDB MCP server.
# `check_for_update_on_startup` and `mcp_servers.<id>.url` are in the 0.157.1 config schema
# (codex-rs/core/config.schema.json at rust-v0.157.1). Same lines as the first boot
# (README.md, "First boot").
codexrc="$AGENT_HOME/.codex/config.toml"
if ! as_agent test -f "$codexrc"; then
  printf '# workshop defaults (zab: workshop/ami/README.md)\napproval_policy = "never"\nsandbox_mode = "danger-full-access"\n' \
    | sudo -u "$AGENT" tee "$codexrc" >/dev/null
fi
# Everything under /home/agent is read as agent: the home is 0750 on 24.04, so a test, grep or
# cat run as ubuntu fails there (codex round 2 on PR #56; the smoke test checks the same way).
if ! as_agent grep -q '^check_for_update_on_startup' "$codexrc"; then
  # prepended, so that it is a root key even when the file ends inside a table
  as_agent bash -c 'printf "check_for_update_on_startup = false\n" | cat - "$1" > "$1.tmp" && mv "$1.tmp" "$1"' _ "$codexrc"
fi
as_agent grep -q '^\[mcp_servers\.lmfdb\]' "$codexrc" \
  || printf '\n[mcp_servers.lmfdb]\nurl = "%s"\n' "$LMFDB_MCP_URL" | sudo -u "$AGENT" tee -a "$codexrc" >/dev/null
# lean-lsp-mcp over stdio (keys `command`, `startup_timeout_sec`, `tool_timeout_sec` in the
# 0.157.1 config schema; defaults 30 s and 300 s). A Mathlib build or a slow goal can take
# minutes, so the tool timeout is 15 minutes.
as_agent grep -q '^\[mcp_servers\.lean-lsp\]' "$codexrc" \
  || printf '\n[mcp_servers.lean-lsp]\ncommand = "%s"\nstartup_timeout_sec = 60\ntool_timeout_sec = 900\n' \
    "$AGENT_HOME/.local/bin/lean-lsp-mcp" | sudo -u "$AGENT" tee -a "$codexrc" >/dev/null
# No plugin for either agent: the lean4 plugin of the images from AMI v2 (D22) through the Nov 18
# one is off the image since #1302 (Drew, Dec 6; DECISIONS D47). Step 6 stops a builder that
# still has one.

# --- 6. Claude Code, the pinned binary, with no installer (#1413) -----------------------------
# The pin's own linux-x64 binary, from Anthropic's release bucket, is checked against
# CLAUDE_SHA256 before anything runs it (fetch_checked), then laid out as the native installer
# lays it out and as workshop/admin/agent_clis.py places it on a VM: the file
# ~/.local/share/claude/versions/<version>, and ~/.local/bin/claude an absolute link to it, the
# managed launcher of Anthropic's setup page ("Restore the managed launcher"). Until #1413 the
# installer, https://claude.ai/install.sh, ran the newest release, `latest`, as agent (who has
# passwordless sudo) to install the pin, before any check. What 2.1.311's and 2.1.358's own
# `claude install <version>` sets up besides the file and the link (DECISIONS, 2026-12-08 and
# #1939's row of 2026-12-27): three keys of
# ~/.claude.json, written below before claude first runs. The rest of it finds nothing to do on a
# clean builder (old versions, npm's and ~/.claude/local's installs, a `claude` shell alias), and
# its shell integration only prints advice when ~/.local/bin isn't on PATH.
log "claude $CLAUDE_VERSION"
CLAUDE_URL="https://downloads.claude.ai/claude-code-releases/$CLAUDE_VERSION/linux-x64/claude"
CLAUDE_VERSIONS="$AGENT_HOME/.local/share/claude/versions"
# The installed binary is the pin's (#1328): ~/.local/bin/claude must resolve, read whole
# (`readlink -z`: a name can end in a newline), to exactly versions/<version> under agent's
# resolved home, a path with no link in it (links before it pass, chained or relative: the file
# checked is the one claude runs), an executable regular file whose SHA-256 is CLAUDE_SHA256.
# Exits 1 with the reason on stderr. It decides whether to install, rather than an unchecked
# binary's `--version`, gates this step, and the smoke tests check it again (Codex rounds 1 to 3
# on #1393).
CLAUDE_PINNED='bin=; IFS= read -r -d "" bin < <(readlink -ez ~/.local/bin/claude)
want=$(readlink -e ~)/.local/share/claude/versions/$1
[ -n "$bin" ] && [ "$bin" = "$want" ] && [ -f "$bin" ] \
  || { echo "~/.local/bin/claude is ${bin:-missing}, not versions/$1" >&2; exit 1; }
[ -x "$bin" ] || { echo "$bin is not executable" >&2; exit 1; }
sum=$(sha256sum <"$bin") && sum=${sum%% *}
[ "$sum" = "$2" ] || { echo "$bin: SHA-256 $sum, not the pinned $2" >&2; exit 1; }'
# As agent, with the system's bash, readlink and sha256sum: as_agent puts ~agent/.local/bin first
# on PATH, where a reused builder could hold its own (Codex round 4 on #1393). The same for the
# tools that place the binary (as_agent_sys).
claude_pinned() {
  as_agent /usr/bin/env PATH=/usr/bin:/bin /bin/bash -c "$CLAUDE_PINNED" _ "$CLAUDE_VERSION" \
    "$CLAUDE_SHA256"
}
as_agent_sys() { as_agent /usr/bin/env PATH=/usr/bin:/bin "$@"; }
# Exits 1 unless each of .local/share/claude/versions under agent's resolved home is a directory,
# not a link, or is missing with all below it: where the probe looks, and the only place the step
# writes and prunes. A passing probe implies it (Codex rounds 1 and 3 on #1432; `test -L` on each,
# since `readlink -m` passes a link loop). workshop/admin/agent_clis.py's versions_unlinked too.
CLAUDE_UNLINKED='p=$(readlink -e ~) || exit 1
for part in .local share claude versions; do
  p=$p/$part
  if [ -L "$p" ] || { [ -e "$p" ] && [ ! -d "$p" ]; }; then
    echo "$p is a link or not a directory, on the way to versions/" >&2; exit 1
  fi
  [ -e "$p" ] || exit 0
done'
if ! claude_pinned 2>/dev/null; then
  tmp=$(mktemp -d -p "$SCRATCH")
  chmod 0755 "$tmp"
  fetch_checked "$CLAUDE_SHA256" "$tmp/claude" "$CLAUDE_URL"  # another digest stops the build
  as_agent_sys /bin/bash -c "$CLAUDE_UNLINKED"
  as_agent_sys mkdir -p "$CLAUDE_VERSIONS"
  as_agent_sys install -T -m 0755 "$tmp/claude" "$CLAUDE_VERSIONS/$CLAUDE_VERSION"
  rm -rf "$tmp"
fi
# The launcher, a direct link, in every case: one through another entry of versions/ passes the
# probe, and the prune below would leave it dangling (Codex round 1 on #1432). Then only the pin
# is kept: a builder from an older image (`build_ami.py --base-ami`) also has that image's
# version, unlinked (#1393's review, N4).
as_agent_sys ln -sfnT "$CLAUDE_VERSIONS/$CLAUDE_VERSION" "$AGENT_HOME/.local/bin/claude"
as_agent_sys find "$CLAUDE_VERSIONS" -mindepth 1 -maxdepth 1 ! -name "$CLAUDE_VERSION" \
  -exec rm -rf -- {} +
if ! claude_pinned; then
  echo "Claude Code $CLAUDE_VERSION isn't the pinned binary (above): CLAUDE_SHA256 is" \
    "src/zab/pins.py's, or build_ami.py --claude-sha256's with another --claude-version" >&2
  exit 1
fi
# The keys the pin's `claude install` writes when installMethod isn't "native" (2.1.311's
# installLatest, read; 2.1.358's, run in a sandbox, #1939): without them 2.1.311's `claude
# doctor` flags the install and advises `claude install`,
# which DISABLE_UPDATES, below, refuses. None of the three is in the vendor's documentation: at
# another pin, read its `claude install` again and add its verification row, which a test asks
# for (tests/workshop/test_ami_installers.py, #1413). Merged into an existing file, every other key kept;
# one that isn't a JSON object stops the build. They are no update lock: with the third, 2.1.311
# ignores `autoUpdates: false` (#1432's review). The managed settings below are.
as_agent /usr/bin/python3 -I - "$AGENT_HOME/.claude.json" <<'PY'
import json, os, shutil, sys, tempfile
path = sys.argv[1]
data = json.load(open(path)) if os.path.exists(path) else {}
data.update(installMethod="native", autoUpdates=False, autoUpdatesProtectedForNative=True)
# written beside, 0600 and under a name no link has, then renamed into place whole (#1413)
with tempfile.NamedTemporaryFile("w", dir=os.path.dirname(path), delete=False) as f:
    json.dump(data, f)
if os.path.exists(path):
    shutil.copymode(path, f.name)
os.replace(f.name, path)
PY
# Updates off through the managed settings file: the participant's own settings cannot override
# it, and the CLI reads it under zab.service too. DISABLE_AUTOUPDATER stops the background check
# alone; DISABLE_UPDATES (#1413; DECISIONS, 2026-12-22) also makes `claude update` and `claude
# install` refuse, so that no agent moves a VM off the release's pin. A rollout still does: its
# agent_clis.py places the pinned file itself and runs neither. Verified on 2.1.311 and 2.1.358:
# `claude doctor` then reports "Auto-updates: disabled (set by env: DISABLE_UPDATES)", which names
# this key when both are set. DISABLE_AUTOUPDATER stays. Same as the first boot.
sudo install -d -m 0755 /etc/claude-code
# claude.ai connectors off as well (Drew, Sun 20:42 on #36; DECISIONS): an interactive `claude`
# over SSH must not reach the participant's Gmail or Drive either. CLAUDE_CODE_CERT_STORE=system
# (#882): the requests that take Claude Code's own CA list trust the system store alone, not
# also its bundled roots, unless the system store is empty. On 2.1.283, the pin before v0.2.22,
# those were seen to include the messages API and its settings fetches, and by a reading of its
# bundle a request without that list, such as a plain `fetch`, got the bundled roots, emSign ECC
# Root CA - G3 among them (#859). On 2.1.311, the pin from v0.2.22 to v0.2.28, what the setting
# does is in DECISIONS' verification log, #1328's T1 and T2 row (2026-12-07); a byte search found
# none of G3's forms in it, nor in 2.1.358, the pin since (DECISIONS 2026-12-07 and #1939's G3 row
# of 2026-12-27; its SHA-256 is there, on the CLI's own deny list, #1328). cleanupPeriodDays (#1811): by default, Claude Code deletes a session's transcript 30
# days after its last use, and a topic older than that then starts a new conversation; ten years,
# its documentation's own example for keeping them (0 is refused). Merged into an existing file,
# every other key kept; one that isn't a JSON object stops the build. The same lines as the first
# boot's (aws_common.COMMON_FIRST_BOOT).
sudo python3 - /etc/claude-code/managed-settings.json <<'PY'
import json, os, sys
path = sys.argv[1]
data = json.load(open(path)) if os.path.exists(path) else {}
data.setdefault("env", {})["DISABLE_AUTOUPDATER"] = "1"
data["env"]["DISABLE_UPDATES"] = "1"  # no update but a rollout's (#1413)
data["env"]["CLAUDE_CODE_CERT_STORE"] = "system"  # Claude Code's own CA list (#882)
data["disableClaudeAiConnectors"] = True  # claude.ai connectors off (issue #36, DECISIONS)
data["cleanupPeriodDays"] = 3650  # no transcript deleted at 30 days, its default (#1811)
with open(path, "w") as f:
    json.dump(data, f)
PY
sudo chmod 0644 /etc/claude-code/managed-settings.json
# The LMFDB MCP server at user scope. `claude mcp add --scope user` writes `mcpServers` plus
# first-start bookkeeping to ~/.claude.json and nothing about onboarding (verified on 2.1.285), so
# the participant's first login still runs it. The builder's machine and user ids are dropped in
# the housekeeping step at the very end (after the smoke test ran claude); the CLI generates
# fresh ones on each VM.
as_agent "$AGENT_HOME/.local/bin/claude" mcp get lmfdb >/dev/null 2>&1 \
  || as_agent "$AGENT_HOME/.local/bin/claude" mcp add --transport http --scope user lmfdb "$LMFDB_MCP_URL"
# lean-lsp-mcp at user scope, by absolute path (the CLI does not expand `~`). `mcp get` starts
# the server, so it doubles as the smoke check.
as_agent "$AGENT_HOME/.local/bin/claude" mcp get lean-lsp >/dev/null 2>&1 \
  || as_agent "$AGENT_HOME/.local/bin/claude" mcp add --scope user lean-lsp -- "$AGENT_HOME/.local/bin/lean-lsp-mcp"
# No plugin installed for either agent (#1302, DECISIONS D47), and none left behind: a builder
# started from an older workshop image (`build_ami.py --base-ami`) still has the lean4 plugin
# those images carried, which this build doesn't remove, so it stops here (Codex rounds 1 to 4 on
# #1306). So does any other plugin: one from a Claude marketplace, or an entry of the `plugins`
# table of Codex's config.toml, read as TOML. Claude Code's own built-in plugins (`…@builtin`)
# pass: the pin, 2.1.358, lists eight, enabled by default (#1939), where 2.1.311 listed none, `[]`
# on an instance from the Dec 7 check image (#1306).
# Claude's list and Codex's config must be readable, or the step stops too. So does a `claude
# plugin list --json` that exits non-zero, whatever it printed: a list it didn't finish may be
# partial, and 2.1.311's exited 0 on the clean builder of that check build, which passed this
# step. The stop names its status and its stderr's last line (#1393's review, N6). The list is
# read whole (`jq -s`): one JSON array, so that no output fails with any jq (Codex round 5 on
# #1306, for jq 1.6). `codex plugin list`, whose output can't be checked where
# Codex doesn't run, only adds its `lean4@` lines. NO_PLUGINS exits 0 when there is none, else 1
# with the reason on stderr: Python's own, too, for a config.toml it can't read.
NO_PLUGINS='left() { echo "$1" >&2; exit 1; }
! test -e ~/.claude/plugins/marketplaces/lean4-skills || left "Claude: the lean4-skills marketplace"
err=$(mktemp) && trap "rm -f -- \"$err\"" EXIT
list=$(claude plugin list --json </dev/null 2>"$err") || { s=$?; why=$(tail -n 1 "$err")
  left "Claude: claude plugin list --json exited $s${why:+: $why}"; }
jq -se "length == 1 and (.[0] | type == \"array\")" <<<"$list" >/dev/null 2>&1 \
  || left "Claude: its plugin list is not one JSON array"
others=$(jq -r ".[].id | select(endswith(\"@builtin\") | not)" <<<"$list" 2>/dev/null) \
  || left "Claude: its plugin list has an entry without an id"
[ -z "$others" ] || left "Claude: $(tr "\n" " " <<<"$others")"
toml="import sys, tomllib; p = tomllib.load(open(sys.argv[1], \"rb\")).get(\"plugins\")
sys.exit(\"plugins = %r\" % (p,) if p else None)"
why=$(/usr/bin/python3 -I -c "$toml" ~/.codex/config.toml 2>&1) \
  || left "Codex: ~/.codex/config.toml: $(tail -n 1 <<<"$why")"
! timeout 60 codex plugin list </dev/null 2>/dev/null | grep -q lean4@ || left "Codex: codex plugin list names lean4@"'
if ! as_agent bash -c "$NO_PLUGINS"; then
  echo "the builder has an agent plugin installed, or can't list them (above; an older workshop" \
    "image as its base?): build from a clean Ubuntu 24.04 image, build_ami.py's default (#1302)" >&2
  exit 1
fi

# --- 7. zab (tools only; the bridge is configured at rollout, ../admin/README.md §2) -----------
log "zab $ZAB_TAG"
if [ -n "$ZAB_WHEEL" ]; then
  # The wheel usually sits under /home/ubuntu, which agent cannot traverse (home directories
  # are 0750 on Ubuntu 24.04), so stage an agent-readable copy in a world-searchable directory.
  staged=$(mktemp -d -p "$SCRATCH" zab-wheel.XXXXXX)
  chmod 0755 "$staged"
  sudo install -o "$AGENT" -g "$AGENT" -m 0644 "$ZAB_WHEEL" "$staged/$(basename "$ZAB_WHEEL")"
  as_agent "$AGENT_HOME/.local/bin/uv" tool install -q --force "$staged/$(basename "$ZAB_WHEEL")"
  rm -rf "$staged"
else
  as_agent "$AGENT_HOME/.local/bin/uv" tool install -q --force "git+${ZAB_REPO}@${ZAB_TAG}"
fi

# --- 8. Magma (optional) ----------------------------------------------------------------------
# Magma is installed under the deployer's licence. Besides its licence file, Magma's licence may
# need host-specific setup at every boot: the deployer supplies a script that performs it
# (MAGMA_LICENCE_SETUP), and the image runs it as root through magma-licence.service, a oneshot
# ordered before logins and user services (so before the bridge and the agents start Magma).
# build.sh neither reads nor checks the script (build_ami.py looks only at its #! line); the smoke
# test checks that Magma runs (README.md, "Magma's licence"). Logins wait for the network and
# then for the script: 120 s to start, and 10 s for each of systemd's two stop signals if it
# overruns, so a script that hangs holds them back for about two and a half minutes at most.
if [ -n "$MAGMA_TARBALL" ]; then
  log "Magma"
  sudo install -d -m 0755 /usr/local/magma
  # The tarball may carry the tree directly or under one top-level directory (e.g. `magma/`).
  if [ "$(magma_layout "$MAGMA_TARBALL")" = nested ]; then
    sudo tar -xzf "$MAGMA_TARBALL" -C /usr/local/magma --strip-components=1
  else
    sudo tar -xzf "$MAGMA_TARBALL" -C /usr/local/magma
  fi
  sudo chown -R root:root /usr/local/magma
  sudo chmod 0755 /usr/local/magma/magma /usr/local/magma/magma.exe
  sudo install -m 0644 "$MAGMA_PASSFILE" /usr/local/magma/magmapassfile
  sudo rm -f /usr/local/magma/magmapassfile_cloud /usr/local/magma/oldmagmapassfile
  # The driver computes ROOT from its own path (readlink -f); an older driver with a hardcoded
  # ROOT is rewritten, and nothing may still point at /opt/magma (PM review on #56).
  if ! grep -q 'readlink -f' /usr/local/magma/magma; then
    sudo sed -i 's|^ROOT=.*|ROOT="/usr/local/magma"|' /usr/local/magma/magma
  fi
  if grep -q '/opt/magma' /usr/local/magma/magma; then
    echo "the magma driver still refers to /opt/magma; fix the tarball's driver script" >&2
    exit 1
  fi
  sudo ln -sf /usr/local/magma/magma /usr/local/bin/magma
  if [ -n "$MAGMA_LICENCE_SETUP" ]; then
    sudo install -o root -g root -m 0700 "$MAGMA_LICENCE_SETUP" /usr/local/sbin/magma-licence-setup
    sudo tee /etc/systemd/system/magma-licence.service >/dev/null <<'EOF'
[Unit]
Description=The deployer's Magma licence setup (zab: workshop/ami/README.md)
Wants=network-online.target
After=network-online.target
Before=systemd-user-sessions.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/magma-licence-setup
RemainAfterExit=yes
TimeoutStartSec=120
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable magma-licence.service >/dev/null 2>&1
    # Once per boot, as at boot: on a second run of build.sh the unit is active and stays so.
    if ! sudo systemctl start magma-licence.service; then
      echo "the Magma licence setup failed: sudo journalctl -u magma-licence.service" >&2
      exit 1
    fi
  else
    echo "no MAGMA_LICENCE_SETUP: Magma runs only where its licence file alone suffices"
  fi
fi

# --- 9. SageMath through conda ----------------------------------------------------------------
# conda-forge has sage 10.9 builds for linux-64 and python 3.12 (api.anaconda.org, 2026-10-02).
# Miniforge comes as one release's installer, a shell script that carries its packages, checked
# against its SHA-256 before agent runs it (#1413; until then, whatever `latest` was, unchecked).
# With -b it installs those packages offline into ~/miniforge and edits no shell file. A
# ~/miniforge already there, a rerun's or an older image's (`--base-ami`), is kept as it is.
MINIFORGE_VERSION=26.9.4-2
MINIFORGE_SHA256=bbaf16b3897da24c4be50315934ba74848f617b4495982841d6a0a60e0edbbdf
if [ "${WITH_SAGE:-0}" = "1" ]; then
  log "SageMath $SAGE_VERSION via conda"
  if ! as_agent test -x "$AGENT_HOME/miniforge/bin/conda"; then
    tmp=$(mktemp -d -p "$SCRATCH")
    chmod 0755 "$tmp"
    fetch_checked "$MINIFORGE_SHA256" "$tmp/miniforge.sh" \
      "https://github.com/conda-forge/miniforge/releases/download/$MINIFORGE_VERSION/Miniforge3-$MINIFORGE_VERSION-Linux-x86_64.sh"
    as_agent /bin/bash "$tmp/miniforge.sh" -b -p "$AGENT_HOME/miniforge"
    rm -rf "$tmp"
  fi
  # 10.9's `sage --version` prints just "10.9" (older ones "SageMath version 10.x, …"; #474)
  if ! as_agent bash -c "~/miniforge/envs/sage/bin/sage --version 2>/dev/null | grep -qE '(^| )$SAGE_VERSION(,|\$)'"; then
    as_agent bash -c "~/miniforge/bin/conda create -y -q -n sage -c conda-forge 'sage=$SAGE_VERSION' 'python=$SAGE_PYTHON'"
  fi
  # Both environments' trust stores (#671, #816), none with emSign ECC Root CA - G3 from these
  # versions on: ca-certificates' ssl/cacert.pem; certifi's, which by its build is a cacert.pem
  # of its own or that one; and pip's vendored certifi, which pip loads beside the system's.
  # The pinned installer may carry older ones. Nothing to do where all three
  # are new enough already (the smoke test reads what each environment's certifi returns).
  for env in base sage; do
    as_agent "$AGENT_HOME/miniforge/bin/conda" install -y -q -n "$env" -c conda-forge \
      'ca-certificates>=2026.10.23' 'certifi>=2026.10.23' 'pip>=26.2.2'
  done
  # ~/.local/bin/sage is files/bin/sage, which puts the environment's bin first on PATH as
  # `conda activate` does: conda's launcher doesn't, and Sage's giac(), r() and gap() then find
  # no program or a system copy (issue #474, review on #480). It replaces the old symlink.
  as_agent rm -f "$AGENT_HOME/.local/bin/sage"
  as_agent install -m 0755 "$FILES/bin/sage" "$AGENT_HOME/.local/bin/sage"
fi

# --- 10. Lean 4 and Mathlib (PM's AMI v2 list, item 2) ----------------------------------------
# elan v4.2.4 (release tarball, sha256 below), Lean v4.36.0 (commit 611c117b, the latest stable
# on Dec 14), and a Lake project ~/lean/workspace on Mathlib's tag v4.36.0 (fc4f59e5, checked
# below). `lake new … math` writes `rev = "v4.36.0"`; the fetch, by commit, runs `cache get`
# itself; `cache get` is retried for mirror failures; `lake build Mathlib` then writes the few
# trace files the cache lacks, without which comparator's read-only sandboxed build fails with
# "permission denied"
# (rehearsed on the development machine for v4.36.0, Dec 14 (#1539): 48 s from scratch, .lake
# 7.4G by `du -sh`, ~/.cache/mathlib 458 MB, the archives `cache get` unpacked, which step 12c
# deletes; v4.34.1's were 127 s, 7.7 GB and 449 MB).
ELAN_VERSION=v4.2.4
ELAN_SHA256=42b94d4244e8353142c456ec0e4ca6528fd898a6c604d4059f494e706e431f63
LEAN_TOOLCHAIN=leanprover/lean4:v4.36.0
LEAN_COMMIT=611c117bfaf7b7ae1cfcf246ce6fba31e8f509e9
MATHLIB_TAG=v4.36.0
MATHLIB_COMMIT=fc4f59e577feb1a4956671bc04ac18aaaf8cd842
as_lean() { as_agent env PATH="$AGENT_HOME/.elan/bin:$AGENT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" "$@"; }
log "Lean $LEAN_TOOLCHAIN, Mathlib $MATHLIB_TAG"
if ! as_agent test -x "$AGENT_HOME/.elan/bin/lean"; then
  tmp=$(mktemp -d -p "$SCRATCH")
  chmod 0755 "$tmp"
  fetch_checked "$ELAN_SHA256" "$tmp/elan.tar.gz" \
    "https://github.com/leanprover/elan/releases/download/$ELAN_VERSION/elan-x86_64-unknown-linux-gnu.tar.gz"
  tar -xzf "$tmp/elan.tar.gz" -C "$tmp"
  as_agent "$tmp/elan-init" -y --no-modify-path --default-toolchain "$LEAN_TOOLCHAIN"
  rm -rf "$tmp"
fi
# elan was installed with --no-modify-path: the participant's shells get ~/.elan/bin the way its
# installer would add it, in ~/.profile (login shells, `ssh`, `bash -lc`) and ~/.bashrc
# (interactive shells; Ubuntu's returns early for non-interactive ones). The bridge's services
# get it from push_config's service_path_prepend (codex review on #79).
for rc in .profile .bashrc; do
  as_agent bash -c 'grep -q "\.elan/bin" ~/"$1" 2>/dev/null \
    || printf "\n# Lean (elan)\nexport PATH=\"\$HOME/.elan/bin:\$PATH\"\n" >> ~/"$1"' _ "$rc"
done
# elan downloads the toolchain without a checksum: check the commit the binary reports instead.
as_lean lean --version | grep -q "commit $LEAN_COMMIT" \
  || { echo "lean is not $LEAN_TOOLCHAIN ($LEAN_COMMIT)" >&2; exit 1; }
# The image's projects name Mathlib by its tag, and a tag can move: it must name the pinned commit
# (Codex round 1 on #1541), the peeled one if the tag is annotated. ls-remote matches a pattern
# against any tail of a ref (`refs/tags/x/refs/tags/v4.36.0` too), so only the exact names count
# (round 2).
as_lean bash -c 'test "$(git ls-remote https://github.com/leanprover-community/mathlib4 \
  "refs/tags/$1" "refs/tags/$1^{}" | awk -v r="refs/tags/$1" '\''$2 == r { c = $1 }
  $2 == r "^{}" { p = $1 } END { print (p != "" ? p : c) }'\'')" = "$2"' _ "$MATHLIB_TAG" "$MATHLIB_COMMIT" \
  || { echo "Mathlib's tag $MATHLIB_TAG is not $MATHLIB_COMMIT" >&2; exit 1; }
# Lake fetches Mathlib and at once runs its code: its lakefile, and the `cache get` of its
# post-update hook. So it fetches by the commit, never by the tag, which could have moved since the
# check above (#1542): `lake new --offline` only writes the project; `rev` is the commit while
# `lake update` fetches; then the tag goes back in the lakefile and, as `inputRev`, in the
# manifest, which are then byte for byte what `lake new … math` leaves (compared on the
# development machine, 2026-12-23). `lake update` writes the manifest before the hook runs: if the
# cache's mirror fails there, the retry loop below takes over; and a rerun after a build cut off
# there finds both files naming the commit, and puts the tag back (Codex on #1697).
as_lean bash -c 'set -e; mkdir -p ~/lean; cd ~/lean
  if ! [ -d workspace ]; then
    lake "+$1" new workspace math --offline; cd workspace
    sed -i "s/^rev = \"$2\"\$/rev = \"$3\"/" lakefile.toml
    grep -qx "rev = \"$3\"" lakefile.toml || { echo "lake new wrote no rev = \"$2\"" >&2; exit 1; }
    lake update --keep-toolchain || [ -f lake-manifest.json ]
  fi
  cd ~/lean/workspace
  sed -i "s/^rev = \"$3\"\$/rev = \"$2\"/" lakefile.toml
  sed -i "s/\"inputRev\": \"$3\"/\"inputRev\": \"$2\"/" lake-manifest.json' \
  _ "$LEAN_TOOLCHAIN" "$MATHLIB_TAG" "$MATHLIB_COMMIT"
# Mathlib's own `inputRev` in the manifest: its dependency Cli has the same tag as its own.
MATHLIB_NAMED='import json, sys
named = [p.get("inputRev") for p in json.load(open(sys.argv[1]))["packages"] if p["name"] == "mathlib"]
sys.exit(named != [sys.argv[2]])'
as_lean bash -c 'cd ~/lean/workspace && grep -qx "rev = \"$1\"" lakefile.toml \
  && /usr/bin/python3 -I -c "$2" lake-manifest.json "$1"' _ "$MATHLIB_TAG" "$MATHLIB_NAMED" \
  || { echo "~/lean/workspace does not pin Mathlib $MATHLIB_TAG" >&2; exit 1; }
# And the checkout must be that commit, also in a workspace that was there already.
as_lean bash -c 'test "$(git -C ~/lean/workspace/.lake/packages/mathlib rev-parse HEAD)" = "$1"' \
  _ "$MATHLIB_COMMIT" || { echo "Mathlib is not $MATHLIB_TAG ($MATHLIB_COMMIT)" >&2; exit 1; }
as_lean bash -c 'cd ~/lean/workspace && for i in 1 2 3 4 5; do lake exe cache get >/dev/null && exit 0; echo "cache get failed ($i), retrying" >&2; sleep 20; done; exit 1'
as_lean bash -c 'cd ~/lean/workspace && lake build >/dev/null && lake build Mathlib >/dev/null'
# One shared, read-only Mathlib (issue #205): the workspace's packages are renamed to
# /opt/lean/packages/v4.36.0, still agent's (git refuses another user's repositories, and Lake
# runs git in each) but with every write bit off, and linked back; /opt/lean/template/v4.36.0
# is written. Every Lean project links to them through lean-project: megabytes and seconds per
# topic instead of 8 GB and minutes. `push_config.py --lean-shared` does the same on kept VMs.
sudo install -m 0755 "$FILES/bin/lean-project" /usr/local/bin/lean-project
sudo /usr/bin/python3 /usr/local/bin/lean-project --install "$AGENT_HOME/lean/workspace"

# --- 11. comparator, landrun, lean4export, nanoda (PM's AMI v2 list, item 4) -----------------
# Root-owned binaries in /usr/local/lib/comparator, used through /usr/local/bin/comparator-run
# (files/bin). Pins: comparator 865edc14, its newest commit (Oct 14), whose only change is a
# deprecation notice (comparator went into Lean's core as `lake comparator` in v4.35.0), built
# with lean-toolchain set to the workspace's v4.36.0; lean4export df81913e, its tag v4.36.0-rc1
# (it has no v4.36.0 tag), in place of the 5a9a355 (v4.35.0) of comparator's manifest, built by
# Lake with that toolchain: lean4export must match the project's Lean to the patch release, or
# it fails with "incompatible header" (#1539: on the development machine, Dec 14, both built in
# 5 s and the suite passed 20/20). landrun main 811cfff (0.1.18, what comparator's README names),
# built with Go 1.27.1; nanoda 3a24072, built with Rust 1.92.0 (25 s, 1.3 MB). Go, Rust and the
# sources are build-only and removed. landrun targets Landlock ABI 9 (Linux 7.1); comparator
# already passes `--best-effort`, so no wrapper is needed on older kernels. comparator's own
# suite runs with the real landrun below. Lean v4.35 and later ship a `nanoda_bin` of their own,
# which `lake env` puts first on PATH: comparator-run and the suite name this one
# (COMPARATOR_NANODA).
GO_VERSION=1.27.1
GO_SHA256=63d339f0da5ab53635a56f2490a7984dfe12dfcff22ad749f63edaf590168445
LANDRUN_COMMIT=811cfff51ceaf3d9843708aa6d22e9b84ccac8b4
COMPARATOR_COMMIT=865edc14486c3388e9225daa971da8e157488c3e
LEAN4EXPORT_COMMIT=df81913eee5519d5a88ae5b0fd701b5298cc29ab
# Python: the package $2 of the Lake manifest $1 at the commit $3 (Lake checks out the
# manifest's `rev`; `lake update` would resolve the lakefile's branch again).
PIN_PACKAGE='import json, sys
path, name, rev = sys.argv[1:]
data = json.load(open(path))
[entry] = [p for p in data["packages"] if p["name"] == name]
entry["rev"] = rev
json.dump(data, open(path, "w"), indent=1)'
RUSTUP_SHA256=dda7234360b7f578ca8b0ddcb80145646fa61a67c1720a5abc7051b35c9fcb71  # rustup-init 1.29.1
RUST_VERSION=1.92.0
NANODA_COMMIT=3a2407216ee84a75f9e1aead6803d0578be06ae7
LIB=/usr/local/lib/comparator
log "comparator $COMPARATOR_COMMIT"
# $LIB/COMMIT records the comparator commit built (its version in tools.json), and
# $LIB/LEAN4EXPORT lean4export's commit and the toolchain both were built with, each written
# only after the suite below passed; another pin rebuilds (review on #480).
if ! [ -x "$LIB/comparator" ] || ! [ -x "$LIB/landrun" ] || ! [ -x "$LIB/lean4export" ] || ! [ -x "$LIB/nanoda_bin" ] \
  || [ "$(cat "$LIB/COMMIT" 2>/dev/null)" != "$COMPARATOR_COMMIT" ] \
  || [ "$(cat "$LIB/LEAN4EXPORT" 2>/dev/null)" != "$LEAN4EXPORT_COMMIT $LEAN_TOOLCHAIN" ]; then
  sudo install -d -m 0755 "$LIB"
  work=$(mktemp -d -p "$SCRATCH")
  fetch_checked "$GO_SHA256" "$work/go.tar.gz" "https://go.dev/dl/go$GO_VERSION.linux-amd64.tar.gz"
  tar -xzf "$work/go.tar.gz" -C "$work"
  git clone -q https://github.com/Zouuup/landrun "$work/landrun"
  git -C "$work/landrun" checkout -q "$LANDRUN_COMMIT"
  ( cd "$work/landrun" && GOTOOLCHAIN=local GOFLAGS=-mod=readonly GOPATH="$work/gopath" \
      GOCACHE="$work/gocache" "$work/go/bin/go" build -trimpath -o "$work/landrun.bin" ./cmd/landrun )
  sudo install -m 0755 "$work/landrun.bin" "$LIB/landrun"
  fetch_checked "$RUSTUP_SHA256" "$work/rustup-init" \
    "https://static.rust-lang.org/rustup/archive/1.29.1/x86_64-unknown-linux-gnu/rustup-init"
  chmod +x "$work/rustup-init"
  RUSTUP_HOME="$work/rustup" CARGO_HOME="$work/cargo" "$work/rustup-init" -y -q --no-modify-path \
    --profile minimal --default-toolchain "$RUST_VERSION" >/dev/null
  git clone -q https://github.com/ammkrn/nanoda_lib "$work/nanoda"
  git -C "$work/nanoda" checkout -q "$NANODA_COMMIT"
  ( cd "$work/nanoda" && RUSTUP_HOME="$work/rustup" CARGO_HOME="$work/cargo" \
      "$work/cargo/bin/cargo" build --release --locked -q )
  sudo install -m 0755 "$work/nanoda/target/release/nanoda_bin" "$LIB/nanoda_bin"
  chmod -R u+w "$work"  # Go's module cache is read-only
  rm -rf "$work"
  as_lean bash -c 'set -e; src=~/lean/.comparator-src; rm -rf "$src"
    git clone -q https://github.com/leanprover/comparator "$src"; git -C "$src" checkout -q "$1"
    echo "$2" > "$src/lean-toolchain"; /usr/bin/python3 -c "$4" "$src/lake-manifest.json" lean4export "$3"
    cd "$src" && lake build lean4export comparator >/dev/null
    test "$(git -C .lake/packages/lean4export rev-parse HEAD)" = "$3"' \
    _ "$COMPARATOR_COMMIT" "$LEAN_TOOLCHAIN" "$LEAN4EXPORT_COMMIT" "$PIN_PACKAGE"
  sudo install -m 0755 "$AGENT_HOME/lean/.comparator-src/.lake/build/bin/comparator" \
    "$AGENT_HOME/lean/.comparator-src/.lake/packages/lean4export/.lake/build/bin/lean4export" "$LIB/"
  # comparator's own suite with the real landrun, lean4export and nanoda on this kernel (the
  # fleet's): 20/20 on the development machine for v4.36.0 (Linux 7.2, Landlock ABI 10) in 29 s,
  # as for v4.34.1 (Linux 7.0, ABI 8) in 38 s.
  out=$(as_lean env PATH="$LIB:$AGENT_HOME/.elan/bin:/usr/bin:/bin" COMPARATOR_NANODA="$LIB/nanoda_bin" \
    bash -c 'cd ~/lean/.comparator-src && lean --run runtests.lean' 2>&1) || true
  printf '%s\n' "$out" | tail -n 5
  grep -q "All tests passed" <<<"$out" || { echo "comparator's test suite failed" >&2; exit 1; }
  as_agent rm -rf "$AGENT_HOME/lean/.comparator-src"
  echo "$COMPARATOR_COMMIT" | sudo tee "$LIB/COMMIT" >/dev/null
  echo "$LEAN4EXPORT_COMMIT $LEAN_TOOLCHAIN" | sudo tee "$LIB/LEAN4EXPORT" >/dev/null
fi
sudo install -m 0755 "$FILES/bin/comparator-run" /usr/local/bin/comparator-run
echo "kernel $(uname -r), Landlock ABI $(python3 -c 'import ctypes; print(ctypes.CDLL(None).syscall(444, None, 0, 1))')"

# --- 11b. Julia and Oscar (AMI v3, Drew Sun 20:20 on #36) -----------------------------------
# Julia under /opt/julia-<version>, linked from /usr/local/bin (on every PATH, the services'
# too). Oscar in agent's default environment, ~/.julia/environments/v<major.minor>, which plain
# `julia` loads from any directory: Project.toml and Manifest.toml are committed (files/julia/,
# Oscar pinned), so every package version is exact. Precompiled here, so that the first
# `using Oscar` on a VM loads from the cache in seconds instead of compiling for many minutes.
# The package images are compiled for the builder's CPU, the same Zen 4 as the fleet (m7a).
# HomotopyContinuation.jl 2.22.4 is the environment's second package (issue #474): added with
# Pkg's PRESERVE_ALL, so the 157 packages Oscar's pin resolved stay exactly as they were (104
# added); Oscar's own HomotopyContinuationExt is compiled with them.
log "Julia $JULIA_VERSION, Oscar $OSCAR_VERSION, HomotopyContinuation"
JULIA_DIR=/opt/julia-$JULIA_VERSION
if [ ! -x "$JULIA_DIR/bin/julia" ]; then
  tmp=$(mktemp -d -p "$SCRATCH")
  fetch_checked "$JULIA_SHA256" "$tmp/julia.tar.gz" \
    "https://julialang-s3.julialang.org/bin/linux/x64/${JULIA_VERSION%.*}/julia-$JULIA_VERSION-linux-x86_64.tar.gz"
  sudo tar -xzf "$tmp/julia.tar.gz" -C /opt
  rm -rf "$tmp"
fi
sudo ln -sfn "$JULIA_DIR/bin/julia" /usr/local/bin/julia
JULIA_ENV="$AGENT_HOME/.julia/environments/v${JULIA_VERSION%.*}"
as_agent install -d "$JULIA_ENV"
as_agent install -m 0644 "$FILES/julia/Project.toml" "$FILES/julia/Manifest.toml" "$JULIA_ENV"/
start=$SECONDS
as_agent /usr/local/bin/julia -e 'using Pkg; Pkg.instantiate(); Pkg.precompile()'
as_agent /usr/local/bin/julia -e 'using Oscar' </dev/null
as_agent /usr/local/bin/julia -e 'using Oscar, HomotopyContinuation' </dev/null
echo "Julia/Oscar step: $((SECONDS - start)) s, depot $(sudo du -sh "$AGENT_HOME/.julia" | cut -f1)"

# --- 11c. certbot for IP address certificates (refserve, rc6; Drew Sun 20:20, item 5) -------
# In its own venv, from hash-pinned requirements, so that push_config never installs it on 40 VMs.
log "certbot $CERTBOT_VERSION"
# The venv once; the hash-pinned install at every run, so that a rerun on a builder takes the
# file's newer pins too, certifi's for one (#671). With every pin installed it changes nothing.
if ! [ -x /opt/certbot/bin/python ]; then
  sudo "$AGENT_HOME/.local/bin/uv" venv -q --python 3.12 /opt/certbot
fi
sudo env VIRTUAL_ENV=/opt/certbot "$AGENT_HOME/.local/bin/uv" pip install -q --require-hashes \
  -r "$FILES/certbot-requirements.txt"

# --- 12. instructions for both agents (PM's AMI v2 list, item 5) -----------------------------
# Claude reads ~/.claude/CLAUDE.md under `claude -p` (zab passes no --bare or --setting-sources;
# the default account leaves CLAUDE_CONFIG_DIR unset), Codex reads $CODEX_HOME/AGENTS.md
# (codex-rs codex-home/src/instructions at rust-v0.157.1). One text for both (files/).
log "agent instructions"
sudo install -d -o "$AGENT" -g "$AGENT" -m 0755 "$AGENT_HOME/.claude"
sudo install -o "$AGENT" -g "$AGENT" -m 0644 "$FILES/agent-instructions.md" "$AGENT_HOME/.claude/CLAUDE.md"
sudo install -o "$AGENT" -g "$AGENT" -m 0644 "$FILES/agent-instructions.md" "$AGENT_HOME/.codex/AGENTS.md"

# --- 12b. package caches (#997; README.md, "The image's footprint") ---------------------------
# Before the smoke test, which then checks every tool without them. Each is measured as the root
# file system's used space before and after, which counts a hard-linked file once. conda's whole
# package cache (`-f`): its environments hold hard links or copies of its files, never symlinks
# into it (conda's default), and a symlink in ~/miniforge that dangles only after the clean
# stops the build. The cache's own extracted packages hold links that dangle by design (libblas'
# to a file of libopenblas, resolved once both are linked into an environment): they go with
# it, and don't count.
log "package caches"
used_mib() { df -BM --output=used / | tail -n1 | tr -dc 0-9; }
freed() { echo "freed $(($1 - $(used_mib))) MiB: $2"; }
before=$(used_mib)
$APT clean
freed "$before" "apt's package cache"
echo "/usr/share/doc holds $(sudo du -sxm /usr/share/doc | cut -f1) MiB (the dpkg filter of step 1)"
if as_agent test -x "$AGENT_HOME/miniforge/bin/conda"; then
  dangling() { sudo find "$AGENT_HOME/miniforge" -xtype l | sort; }
  had=$(dangling)
  before=$(used_mib)
  as_agent "$AGENT_HOME/miniforge/bin/conda" clean -afy -q >/dev/null
  freed "$before" "conda's package cache"
  left=$(comm -13 <(printf '%s\n' "$had") <(dangling))
  if [ -n "$left" ]; then
    echo "conda clean -f left links dangling in ~/miniforge:" >&2
    printf '%s\n' "$left" >&2
    exit 1
  fi
fi

# --- 12c. Mathlib's downloaded archives (#997): delete ~/.cache/mathlib -----------------------
# The 8,908 `.ltar` files (449 MB) that `cache get` (step 10) unpacked into the workspace, now
# the shared Mathlib. A project on the shared Mathlib builds from the unpacked files and never
# reads them; only `lake exe cache get`, which the agents' instructions forbid in such a project
# and lean-lsp-mcp's `lean_build` runs only when asked (`fetch_cache`, off by default), reads
# them, and without them downloads them again. The smoke test builds a fresh project with no
# network to show that nothing is fetched; if it ever fails for want of them, drop this step.
log "Mathlib's archives"
before=$(used_mib)
as_agent rm -rf "$AGENT_HOME/.cache/mathlib"
freed "$before" "Mathlib's downloaded archives, ~/.cache/mathlib"
echo "the root file system holds $(used_mib) MiB"

# --- 13. smoke test (workshop/ami/README.md) ---------------------------------------------------
log "smoke test"
fail=0
check() { if "$@" >/dev/null 2>&1; then echo "ok   $*"; else echo "FAIL $*"; fail=1; fi; }
# Without -f, so that a gprc (Ubuntu's /etc/gprc, a stray ~/.gprc) shows: a 60x60 identity
# matrix must come back whole, unwrapped in colour codes, without the `[+++]` cut-off marker.
GP_PLAIN='out=$(echo "matid(60)" | gp -q 2>/dev/null); n=$(printf "%s\n" "$out" | wc -l)
[ "$n" -ge 60 ] && ! printf "%s" "$out" | grep -q "\[+++\]" &&
! printf "%s" "$out" | grep -q "$(printf "\033")"'
check bash -c "test \"\$(gp --version-short)\" = '$PARI_VERSION'"
check bash -c 'test "$(command -v gp)" = /usr/local/bin/gp'            # 2.17.4 first on PATH
check as_agent bash -lc 'test "$(command -v gp)" = /usr/local/bin/gp'   # for agent's login shell too
check bash -c 'test "$(gap -q <<<"Print(LoadPackage(\"alnuth\"), \"\\n\");" 2>/dev/null)" = true'  # needs /usr/bin/gp
check bash -c 'test "$(gp -q -f <<<"print(2+2)" 2>/dev/null)" = 4'
check bash -c "$GP_PLAIN"                                                  # no gprc in the way
check as_agent bash -lc "$GP_PLAIN"
check bash -c 'test "$(gp -q -f <<<"print(ellinit(\"11a1\").a6)" 2>/dev/null)" = -20'                      # elldata
check bash -c 'test "$(gp -q -f <<<"print(type(polgalois(x^8-2)))" 2>/dev/null)" = t_VEC'                 # galdata
check bash -c 'test "$(gp -q -f <<<"print(type(ellsea(ellinit([1,0,0,-1,0],nextprime(10^30)))))" 2>/dev/null)" = t_INT' # seadata (SEA)
check bash -c 'test "$(gp -q -f <<<"print(type(galoisgetpol(10,1)))" 2>/dev/null)" = t_VEC'               # galpol
check bash -c 'test "$(gp -q -f <<<"print(type(nflist(\"A5\",[1,2000])))" 2>/dev/null)" = t_VEC'          # nflistdata
check bash -c 'test "$(gap -q <<<"Print(Size(SmallGroup(8,3)), \"\\n\");" 2>/dev/null)" = 8'
check as_agent bash -c "$AGENT_HOME/.local/bin/codex --version | grep -q '$CODEX_VERSION'"
# Step 6's check again, before claude runs here; a mismatch stops the smoke test, so that no
# claude below runs a binary it refused (Codex round 2 on #1393)
if ! claude_pinned; then
  echo "FAIL claude isn't the pinned binary (above), and no claude check runs"
  echo "smoke test FAILED" >&2
  exit 1
fi
echo "ok   claude $CLAUDE_VERSION is the pinned binary, SHA-256 $CLAUDE_SHA256"
check as_agent bash -c "$AGENT_HOME/.local/bin/claude --version | grep -q '$CLAUDE_VERSION'"
check as_agent "$AGENT_HOME/.local/bin/zab" --version
check as_agent "$AGENT_HOME/venv/bin/python" -c "import cypari2"
check sudo -u "$AGENT" sudo -n true
check as_agent grep -q '^check_for_update_on_startup = false' "$codexrc"
check as_agent grep -q '^\[mcp_servers\.lmfdb\]' "$codexrc"
# #1413: updates are off by DISABLE_UPDATES, not DISABLE_AUTOUPDATER alone, and the install
# configuration step 6 wrote is the one this Claude Code expects of a native install; without it
# the doctor warns "Running native installation but config install method is 'not set'".
doctor=$(as_agent "$AGENT_HOME/.local/bin/claude" doctor </dev/null 2>&1) || true
check grep -qxF 'Auto-updates: disabled (set by env: DISABLE_UPDATES)' <<<"$doctor"
check grep -qxF 'Config install method: native' <<<"$doctor"
check bash -c '! grep -i "install method is"' <<<"$doctor"
check as_agent bash -c "$AGENT_HOME/.local/bin/claude mcp get lmfdb 2>/dev/null | grep -q '$LMFDB_MCP_URL'"
if [ -n "$MAGMA_TARBALL" ]; then
  if [ -n "$MAGMA_LICENCE_SETUP" ]; then check systemctl is-active magma-licence.service; fi
  # A computation that comes back is what shows the licence accepted, however the host meets it.
  if as_agent bash -c 'test "$(echo "print 2+2;" | timeout 120 magma -b 2>/dev/null | tr -d "[:space:]")" = 4'; then
    echo "ok   magma -b runs print 2+2"
  else
    echo "FAIL magma -b does not print 4 for print 2+2: is its licence accepted on this host? (workshop/ami/README.md)"
    fail=1
  fi
fi
if [ "${WITH_SAGE:-0}" = "1" ]; then
  check as_agent bash -c "test \"\$($AGENT_HOME/.local/bin/sage -c 'print(EllipticCurve(\"11a1\").rank())' 2>/dev/null)\" = 0"
fi
# AMI v2 (PM's list on #36, item 7). Codex: the package layout and the code-mode host.
check as_agent test -x "$CODEX_DIR/bin/codex-code-mode-host"
check as_agent "$CODEX_DIR/bin/codex-code-mode-host" --help
check as_agent bash -c "test \"\$(readlink -f $AGENT_HOME/.local/bin/codex)\" = '$CODEX_DIR/bin/codex'"
# Every bin/ entry codex-package.json names is there and executable (codex_members); the same
# lines as build_ami.py's smoke test
codex_bins='set -o pipefail; jq -r ".. | strings | select(startswith(\"bin/\"))"'
codex_bins="$codex_bins"' "$1/codex-package.json" | { n=0; while IFS= read -r f; do'
codex_bins="$codex_bins"' test -f "$1/$f" && test -x "$1/$f" || exit 1; n=$((n + 1)); done'
codex_bins="$codex_bins"'; test "$n" -gt 0; }'
check as_agent bash -c "$codex_bins" _ "$CODEX_DIR"
check as_agent grep -q '^\[mcp_servers\.lean-lsp\]' "$codexrc"
# Claude: lean-lsp connects. Asked from agent's home: in a folder that isn't trusted, such as `/`,
# where this script runs, 2.1.358 doesn't start the server and shows "Not checked" (2.1.311 did).
check as_agent bash -c "cd ~ && $AGENT_HOME/.local/bin/claude mcp get lean-lsp 2>/dev/null | grep -q 'Status: .*Connected'"
check as_agent test -s "$AGENT_HOME/.claude/CLAUDE.md"
check as_agent test -s "$AGENT_HOME/.codex/AGENTS.md"
# The service PATH push_config renders (item 6): python3 from the venv, lean and lake from elan.
SVC_PATH="$AGENT_HOME/venv/bin:$AGENT_HOME/.elan/bin:$AGENT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
# The participant's own shells: a fresh login shell and an interactive one find Lean too.
check as_agent bash -lc 'command -v lean && command -v lake && command -v comparator-run'
check as_agent bash -ic 'command -v lean && command -v lake' </dev/null
check as_agent env -i HOME="$AGENT_HOME" PATH="$SVC_PATH" bash -c "test \"\$(command -v python3)\" = $AGENT_HOME/venv/bin/python3 && for c in lean lake latexmk comparator-run; do command -v \$c || exit 1; done"
# LaTeX: amsart, tikz-cd, xy, biblatex with biber, cleveref, \mathbb, \mathfrak, \mathscr.
TEX_SMOKE='d=$(mktemp -d) && cp /usr/local/share/workshop/smoke/smoke.tex /usr/local/share/workshop/smoke/smoke.bib "$d" && cd "$d" &&
timeout 300 latexmk -pdf -interaction=nonstopmode -halt-on-error smoke.tex && test -s smoke.pdf &&
grep -q Serre smoke.bbl && ! grep -q "There were undefined references" smoke.log && rm -rf "$d"'
check as_agent bash -c "$TEX_SMOKE"
# Lean: Mathlib imports from the cache (seconds; a rebuild would take hours), one theorem, #eval.
# Lean's exit status counts, not only the #eval line (a theorem error still prints 1024).
check as_lean bash -c 'out=$(cd ~/lean/workspace && timeout 120 lake env lean /usr/local/share/workshop/smoke/Smoke.lean) && grep -qx 1024 <<<"$out"'
# comparator through the wrapper: a sorry'd challenge and its proof, accepted (exit 0).
CMP_SMOKE='d=$(mktemp -d) && cp -r /usr/local/share/workshop/smoke/comparator/. "$d" && cd "$d" &&
timeout 300 comparator-run config.json && cd / && rm -rf "$d"'
check as_lean bash -c "$CMP_SMOKE"
# The shared Mathlib (issue #205): the workspace links it, and a new project's Mathlib file and
# a Mathlib comparator challenge go through it.
check as_agent test -L "$AGENT_HOME/lean/workspace/.lake/packages"
check as_lean lean-project --check --comparator --max-seconds 120
# #997: a fresh project's first `lake build` (lean-project's template imports Mathlib.Tactic)
# in a network namespace of its own, so with no network at all: Lake fetched nothing, and
# ~/.cache/mathlib, deleted in step 12c, didn't come back, so nothing ran Mathlib's cache. The
# scratch project goes at the exit, passed or not: its link first, never what it points to.
# The trap's first command stands alone: with bash 5.2, a signal acted on just after a fork
# gives it the status of the command cut, which would stop a chain there (#1374, #1388).
LAKE_FRESH='d=$(mktemp -d) || exit 1
end() { cd / || :; rm -f "$d/fresh/.lake/packages" && rm -rf "$d"; }; trap end EXIT
lean-project "$d/fresh" && cd "$d/fresh" && timeout 900 lake build && test ! -e ~/.cache/mathlib'
check sudo unshare --net -- runuser -u "$AGENT" -- env -i HOME="$AGENT_HOME" \
  PATH="$AGENT_HOME/.elan/bin:/usr/local/bin:/usr/bin:/bin" bash -c "$LAKE_FRESH"
# AMI v3: Julia on the services' PATH, Oscar precompiled (no "Precompiling" on load), Hecke works:
# the class number of Q(sqrt(-5)) is 2. certbot with IP address support.
check bash -c "test \"\$(julia --version)\" = 'julia version $JULIA_VERSION'"
check as_agent env -i HOME="$AGENT_HOME" PATH="$SVC_PATH" bash -c 'test "$(command -v julia)" = /usr/local/bin/julia'
# Oscar's progress output on stderr ends in a carriage return, which `2>&1` puts in front of
# the result ("\r2", first v3 build): strip it before comparing.
OSCAR_SMOKE='out=$(timeout 600 julia -e "using Oscar; Qx, x = polynomial_ring(QQ, :x); K, a = number_field(x^2 + 5); println(order(class_group(K)[1]))" 2>&1) && out=$(tr -d "\r" <<<"$out") && test "$(tail -n1 <<<"$out")" = 2 && ! grep -q Precompiling <<<"$out"'
check as_agent bash -c "$OSCAR_SMOKE"
# Issue #474: HomotopyContinuation and Oscar's extension for it load from the cache as well.
HC_SMOKE='out=$(timeout 900 julia -e "using Oscar, HomotopyContinuation; println(Base.get_extension(Oscar, :HomotopyContinuationExt) !== nothing)" 2>&1) && out=$(tr -d "\r" <<<"$out") && test "$(tail -n1 <<<"$out")" = true && ! grep -q Precompiling <<<"$out"'
check as_agent bash -c "$HC_SMOKE"
check bash -c "/opt/certbot/bin/certbot --version 2>&1 | grep -q '$CERTBOT_VERSION' && /opt/certbot/bin/certbot --help all | grep -q -- --ip-address"
check bash -c 'jq -e ".cleanupPeriodDays == 3650" /etc/claude-code/managed-settings.json'  # #1811
check bash -c 'jq -e ".disableClaudeAiConnectors == true and .env.DISABLE_AUTOUPDATER == \"1\" and .env.DISABLE_UPDATES == \"1\"" /etc/claude-code/managed-settings.json'
# #882: the requests that take Claude Code's own CA list trust the system store alone (step 6),
# which agent reads: a certificate in its bundle, and hashed ones in the directory. An empty or
# unreadable store would make Claude Code fall back to its bundled roots.
check bash -c 'jq -e ".env.CLAUDE_CODE_CERT_STORE == \"system\"" /etc/claude-code/managed-settings.json'
SYSTEM_STORE='grep -q -e "-----BEGIN CERTIFICATE-----" /etc/ssl/certs/ca-certificates.crt && ls /etc/ssl/certs | grep -Eqx "[0-9a-f]{8}\.[0-9]+"'
check as_agent bash -c "$SYSTEM_STORE"
# #882: neither SSL_CERT_FILE nor CODEX_CA_CERTIFICATE is set for agent, in its login shell, its
# user manager's environment (zab.service's) or zab.service's own: either adds roots to the
# system's, Codex's built-in ones among them (#859). The report names each one set.
if ca_env=$(sudo /usr/bin/python3 -I "$FILES/bin/ca_env.py" "$AGENT" 2>&1); then
  printf 'ok   agent environment:\n%s\n' "$ca_env" | sed '2,$s/^/     | /'
else
  printf 'FAIL agent environment:\n%s\n' "$ca_env" | sed '2,$s/^/     | /'
  fail=1
fi
# #671: no trust store the build installed holds a root files/bin/trust_stores.py lists: the
# system's, and the certifi of every Python environment it created: the venv, certbot's, the uv
# tools (lean-lsp-mcp, zab), each read whole; conda's two, their ssl/cacert.pem and the bundles
# their certifi and pip's vendored certifi return (step 9), a path that isn't there if either
# fails; and a uv-managed CPython if one was installed, whose pip vendors a certifi (#816). The
# report shows each certifi's version. As root: agent's home is 0750.
TRUST_PATHS=(/etc/ssl/certs "$AGENT_HOME/venv" /opt/certbot "$AGENT_HOME/.local/share/uv/tools")
if [ "${WITH_SAGE:-0}" = "1" ]; then
  TRUST_PATHS+=("$AGENT_HOME/miniforge/ssl" "$AGENT_HOME/miniforge/envs/sage/ssl")
  WHERE_PY='import certifi; from pip._vendor import certifi as v; print(certifi.where()); print(v.where())'
  for py in "$AGENT_HOME/miniforge/bin/python" "$AGENT_HOME/miniforge/envs/sage/bin/python"; do
    where=$(as_agent "$py" -I -c "$WHERE_PY") || where="$py: certifi.where() failed"
    while IFS= read -r line; do TRUST_PATHS+=("$line"); done <<<"$where"
  done
fi
if as_agent test -d "$AGENT_HOME/.local/share/uv/python"; then
  TRUST_PATHS+=("$AGENT_HOME/.local/share/uv/python")
fi
# uv and uvx are step 4's pin, whose roots lack emSign ECC Root CA - G3 (#816, #1413).
for tool in uv uvx; do
  check as_agent bash -c 'test "$("$1" --version | cut -d" " -f2)" = "$2"' _ \
    "$AGENT_HOME/.local/bin/$tool" "$UV_VERSION"
done
if trust=$(sudo /usr/bin/python3 -I "$FILES/bin/trust_stores.py" "${TRUST_PATHS[@]}" 2>&1); then
  printf 'ok   trust stores:\n%s\n' "$trust" | sed '2,$s/^/     | /'
else
  printf 'FAIL trust stores:\n%s\n' "$trust" | sed '2,$s/^/     | /'
  fail=1
fi
# The tools manifest (issue #474), last: every tool of files/tools.toml, its version and a small
# computation, run as agent with the services' PATH (as the agents run them), and only if all
# pass /etc/zab/tools.json with the versions seen. `!tools` and the agents' instructions read it.
have=""
if [ -n "$MAGMA_TARBALL" ]; then have=magma; fi
if [ "${WITH_SAGE:-0}" = "1" ]; then have="$have${have:+,}sage"; fi
start=$SECONDS
if tools_json=$(as_agent env -i HOME="$AGENT_HOME" USER="$AGENT" LOGNAME="$AGENT" SHELL=/bin/bash \
    LANG=C.UTF-8 PATH="$SVC_PATH" /usr/bin/python3 "$FILES/bin/tools_manifest.py" build \
    --source "$FILES/tools.toml" --image "$IMAGE_NAME" --have "$have"); then
  sudo install -d -m 0755 /etc/zab
  printf '%s\n' "$tools_json" | sudo tee /etc/zab/tools.json >/dev/null
  sudo chmod 0644 /etc/zab/tools.json
  echo "ok   /etc/zab/tools.json: $(jq '.tools | length' /etc/zab/tools.json) tools ($((SECONDS - start)) s)"
else
  echo "FAIL the tools manifest (the FAIL lines above)"
  fail=1
fi
if [ "$fail" -ne 0 ]; then echo "smoke test FAILED" >&2; exit 1; fi
# --- 14. housekeeping, last: nothing below may run claude or write the machine id again ------
# Instance metadata: launch.py sets HttpTokens=required (IMDSv2, ../aws/README.md); nothing
# here depends on IMDS.
sudo rm -f /home/ubuntu/.bash_history "$AGENT_HOME/.bash_history"
# The Macaulay2 packages stay held, as a rollout's apt_repair.py leaves an older image's (#947).
# Step 1d writes no snapshot source any more (#945), so on a fresh builder the removal finds
# nothing; it stays for a rerun on one an older build.sh prepared, since Launchpad expires a PPA's
# snapshots and an expired one fails every `apt-get update`.
sudo apt-mark hold macaulay2 macaulay2-common gfan msolve libmsolve3 >/dev/null
sudo rm -f /etc/apt/sources.list.d/macaulay2.sources
# Image hygiene: package caches, the journal, build leftovers (PM note on #56); conda's went in
# step 12b, and apt's goes again here.
$APT clean
as_agent "$AGENT_HOME/.local/bin/uv" cache clean -q 2>/dev/null || true
sudo rm -rf /tmp/zab-build.* "$AGENT_HOME/.cache/pip"  # a killed run's too
sudo journalctl --rotate --vacuum-time=1s >/dev/null 2>&1 || true
# The smoke test ran claude as agent, which writes fresh machine/user ids into ~/.claude.json:
# drop them again (PM review on #56), so that no two VMs share them.
if as_agent test -f "$AGENT_HOME/.claude.json"; then
  as_agent bash -c 'jq "del(.machineID, .userID)" ~/.claude.json > ~/.claude.json.tmp && mv ~/.claude.json.tmp ~/.claude.json'
fi
# So that each instance runs its first-boot user data and gets its own /etc/machine-id. SSH host
# keys are regenerated per instance by cloud-init (ssh_deletekeys); build_ami.py --smoke checks.
sudo cloud-init clean --logs --machine-id

echo
echo "AMI build complete. Now create the image (workshop/ami/README.md or build_ami.py)."
