#!/usr/bin/env bash
# Install or upgrade the zab admin server from a release tag that a deployer signed
# (docs/ADMIN.md §1.6, §1.7; workshop/adminserver/README.md). Run it on your laptop, from the tag
# you deploy (to review, from the last tag you signed: never a copy you haven't reviewed):
#
#   deploy.sh --review COMMIT --etc DIR [--since TAG]          the diff to read before signing
#   deploy.sh --host HOST --etc DIR --bootstrap --secrets DIR vX.Y.Z        the first install
#   deploy.sh --host HOST --etc DIR [--since TAG] [--downgrade] vX.Y.Z      an upgrade
#   deploy.sh --host HOST --etc DIR --wheel vX.Y.Z      a fleet wheel for !rollout, built here
#
# A deploy, the first install or an upgrade, also takes two options (#772). --expect-diff-sha256
# SHA is the reviewed diff's SHA-256, the one you read: the deploy is refused before its prompt
# if its own diff (from its base: --since's, or the running release) has another, and its review
# is written but not paged again. --with-wheel builds the release's fleet wheel before the prompt
# and places it after the deploy, under the same confirmation; a run that ends before the wheel
# is placed says whether the release was deployed, and prints the --wheel command to paste.
#
# An upgrade restarts the bots, which interrupts the plans in flight (docs/ADMIN.md §2.4 step 6,
# #989). So the server half, once the release is built and before anything is installed, waits
# for any plan applying or approved, up to --plan-wait MINUTES (default 15; 0 refuses at once),
# then refuses, and names the plans pending or being planned. --interrupt-plans REASON skips
# the wait, for a plan that is stuck: the deploy record keeps REASON and the plans it cut.
#
# After a deployer key is replaced (docs/BOOTSTRAP.md §17), --base-signers FILE holds the retired
# keys' allowed_signers lines, which the base may be signed by, never the release deployed (#587).
# The base must then be the release the server runs, at the commit its own deploy record names,
# checked before the review (which then takes --host too) and again at the deploy, whose diff must
# be the one you reviewed (--expect-diff-sha256): a retired key may have leaked, and a base it
# signed could hide code from the review.
#
# --etc DIR holds your copies of the server's admin.toml, allowed_signers, backup_recipients and
# break-glass/*.pub; --secrets DIR, its secrets. --repo DIR is the clone with the tags (default:
# the one this script is in), --out DIR where the reviewed diff and its review are written
# (default: .).
#
# Both halves make the four checks of §1.6: the tag is annotated and signed by a key in
# allowed_signers, its own name is the one requested, the name matches admin.toml's `release`
# pattern, and it is not older than the running release unless --downgrade says so. The server
# half (`--server`) is this script as the tag holds it, run by root through sudo; it installs
# the release at its final path, built by `zab-build`, and switches `current` atomically.
# `!upgrade-server`'s apply helper runs that server half too, as root, with `--in-band P-n` (ADMIN
# §1.6, #569): the plan goes into the record, and the bots' unit is enabled but not restarted,
# since the bot hosts that apply and restarts itself once it has posted the result. Before it,
# that helper runs it with `--build-wheel`: the release's fleet wheel, built here as zab-build
# with the pinned backend and placed for !rollout, unless one is there already.
# ZAB_DEPLOY_SSH, ZAB_DEPLOY_PREFIX, ZAB_DEPLOY_SYSTEMCTL and ZAB_DEPLOY_IMDS exist for the offline
# tests (README).
set -euo pipefail
export LC_ALL=C
unset CDPATH # every `cd` here names a directory, never one CDPATH would find elsewhere (#772)
umask 077

SERVER_DIR=workshop/adminserver # its files are what root runs and installs
LIST=$SERVER_DIR/release-paths
PRIV_LIST=$SERVER_DIR/privileged-paths # what Drew reads himself (D31, D32): --review shows it first
FILES_LIST=$SERVER_DIR/files-host-paths # the files host's code: files_tree (#993)
EMPTY_TREE=4b825dc642cb6eb9a060e54bf8d69288fbee4904
VERSION_RE='^v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(rc(0|[1-9][0-9]{0,5}))?$'
FINAL_RE='^v[0-9]+\.[0-9]+\.[0-9]+$'        # zab.admin.config.RELEASE_PATTERNS["final"]
RC_RE='^v[0-9]+\.[0-9]+\.[0-9]+(rc[0-9]+)?$' # zab.admin.config.RELEASE_PATTERNS["rc"]
PATH_RE='^[A-Za-z0-9_][A-Za-z0-9._+-]*(/[A-Za-z0-9_][A-Za-z0-9._+-]*)*$'
FILE_RE='^[A-Za-z0-9_.][A-Za-z0-9._@+-]*(/[A-Za-z0-9_.][A-Za-z0-9._@+-]*)*$' # each file of a release path
HEX_RE='^[0-9a-f]{40}([0-9a-f]{24})?$'
SHA_RE='^[0-9a-f]{64}$'
WHEEL_MAX=$((64 * 1024 * 1024)) # zab.admin.kept.WHEEL_MAX: a larger wheel is a damaged copy
HOST_RE='^[A-Za-z0-9_][A-Za-z0-9._@-]*$'
WAIT_RE='^(0|[1-9][0-9]?|1[01][0-9]|120)$'                     # --plan-wait's minutes (#989)
REASON_RE='^[A-Za-z0-9][A-Za-z0-9 ._,:;()#+=/@-]{0,199}$'       # --interrupt-plans': JSON as is
CUT_RE='^(unknown|(P-[1-9][0-9]{0,8}( P-[1-9][0-9]{0,8})*)?)$' # the plans it cut, for the record
# A target's server half that runs the check (#1039): python's -m with the module, quoted or
# not, on a line no # comments out before it. The brackets keep it from matching its own line.
INFLIGHT_RE="^[^#]*-m[[:space:]]+[\"']?zab[.]admin[.]inflight[\"']?([[:space:]]|\$)"
# uv on the server, the version VERIFY V9 was checked with: its release tarballs' SHA-256. Its
# built-in roots lack emSign ECC Root CA - G3, which 0.13.3 and earlier hold (#816).
UV_VERSION=0.13.7
UV_SHA256_aarch64=71279f8d3c67241e807b9d8db872d1bf541579fb9f08b7d1eb1682196d1e57dc
UV_SHA256_x86_64=c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83
PACKAGES=(python3 git caddy openssh-client age nftables curl)
# The units this release runs: every deploy enables and restarts them, in this order. The
# sockets first: the starter's service, socket-activated, is stopped, so that the next request
# starts the new release's (`restart`); the archive check's (#374) starts an instance per
# connection, which ends with it, so the next one runs the new release with nothing to stop.
# Then the path units of the config helper (ADMIN §2.9), of the upgrade's two helpers (§1.6,
# #569) and of the bots' restart of the other units (§1.9, #1186), whose oneshots run only on a
# request (restarting a path unit leaves the service it started running: an in-band upgrade
# restarts its own); the bot, which hosts the runner (PR 10); the console's collector and the
# console (ADMIN §4, #489); and the waker after the bot (#348).
SERVICES=(zab-admin-starter.socket zab-archive-check.socket zab-admin-config.path
  zab-admin-upgrade-plan.path zab-admin-upgrade.path zab-admin-restart.path zab-admin-bot.service
  zab-admin-collector.service zab-console.service zab-waker.service)
PER_CONNECTION=" zab-archive-check.socket " # Accept=yes: no service of its own to stop

die() {
  printf 'deploy.sh: %s\n' "$*" >&2
  exit 1
}
note() { printf '%s\n' "$*" >&2; }
# stops_service UNIT: UNIT is a socket whose one service is stopped at a restart (SERVICES).
stops_service() { [[ $1 == *.socket && $PER_CONNECTION != *" $1 "* ]]; }
# git with neither the user's nor the system's configuration, no replace refs, and pathspecs
# taken literally.
g() {
  GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1 GIT_LITERAL_PATHSPECS=1 \
    git -C "$REPO" "$@"
}
sha256() {
  if command -v sha256sum >/dev/null; then sha256sum | cut -d' ' -f1; else shasum -a 256 | cut -d' ' -f1; fi
}
# What a terminal would hide shows as ^X, <U+XXXX> or <XX>: C0 and C1 controls, format characters
# (bidi overrides among them), every default-ignorable code point (zero widths, Hangul fillers,
# variation selectors, tag characters), private use and surrogates, line and paragraph
# separators, any space but the ASCII one and tab, and bytes that are not UTF-8. So `ok`, U+3164,
# ` = True` (U+3164 is a valid Python identifier character) shows as `ok<U+3164> = True`. A line
# with a code point above U+10FFFF, which perl's lax utf8::decode takes, is not UTF-8 either, as
# the plan helper's strict decode has it: each of its bytes above 0x7F shows as <XX> (#975).
sanitize() {
  if command -v perl >/dev/null; then
    perl -ne 'BEGIN { binmode STDOUT, ":utf8" }
      my $d = $_;
      if (utf8::decode($d) && $d !~ /[^\x{0}-\x{10FFFF}]/) { $_ = $d } else { s/([\x80-\xff])/sprintf("<%02X>", ord $1)/ge }
      s/([\x00-\x08\x0b-\x1f\x7f])/sprintf("^%c", ord($1) ^ 64)/ge;
      s/([\x{80}-\x{9f}]|\p{Cf}|\p{Co}|\p{Cs}|\p{Default_Ignorable_Code_Point}|\p{Zl}|\p{Zp}|[\x{115F}\x{1160}\x{3164}\x{FFA0}\x{FE00}-\x{FE0F}\x{E0100}-\x{E01EF}]|[^\S\t\n ])/sprintf("<U+%04X>", ord $1)/ge;
      print'
  else
    cat -v
  fi
}

# --- the checks (both halves) ----------------------------------------------------------------

# admin.toml's top-level `release`: "final" unless it says "rc" (read up to the first table).
release_kind() {
  local value
  value=$(awk '/^[ \t]*\[/ { exit }
    /^[ \t]*release[ \t]*=/ { n++; sub(/^[ \t]*release[ \t]*=[ \t]*/, ""); sub(/[ \t]*(#.*)?$/, ""); v = $0 }
    END { if (n > 1) print "(twice)"; else if (n) print v; else print "\"final\"" }' "$1") ||
    die "$1: unreadable"
  case $value in
    '"final"' | "'final'") echo final ;;
    '"rc"' | "'rc'") echo rc ;;
    *) die "$1: release must be \"final\" or \"rc\", not $value" ;;
  esac
}

# older A B: true when release A comes before B (vX.Y.ZrcN before vX.Y.Z).
older() {
  local a b i
  read -r -a a <<<"$(vkey "$1")"
  read -r -a b <<<"$(vkey "$2")"
  for i in 0 1 2 3 4; do
    if ((a[i] != b[i])); then ((a[i] < b[i])) && return 0 || return 1; fi
  done
  return 1
}
vkey() {
  [[ $1 =~ $VERSION_RE ]] || die "$1: not a release name"
  if [ -n "${BASH_REMATCH[4]}" ]; then
    echo "${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]} 0 ${BASH_REMATCH[5]}"
  else
    echo "${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]} 1 0"
  fi
}

# verify_tag NAME SIGNERS [KIND]: refs/tags/NAME is an annotated tag of a commit, named NAME in
# the tag object itself, signed with an SSH key of SIGNERS, and (with KIND) allowed by admin.toml's
# release pattern. Sets COMMIT. Everything after the lookup goes by object ID, never by name.
verify_tag() {
  local v=$1 signers=$2 kind=${3:-} re obj text header out
  [[ $v =~ $VERSION_RE ]] || die "$v: not a release name (vX.Y.Z or vX.Y.ZrcN); a branch is never deployed"
  if [ -n "$kind" ]; then
    re=$FINAL_RE
    [ "$kind" = final ] || re=$RC_RE
    [[ $v =~ $re ]] || die "$v: a release candidate, and admin.toml has release = \"$kind\""
  fi
  [ -s "$signers" ] || die "$signers: no allowed signers"
  [[ $signers == /* ]] || die "$signers: not an absolute path" # git -C would resolve it elsewhere
  obj=$(g rev-parse --verify --quiet "refs/tags/$v") || die "$v: no such tag (a branch is never deployed)"
  [ "$(g cat-file -t "$obj")" = tag ] || die "$v: a lightweight tag, which has no signature"
  text=$(g cat-file tag "$obj")
  header=${text%%$'\n\n'*}
  [ "$(sed -n 's/^tag //p' <<<"$header")" = "$v" ] ||
    die "refs/tags/$v holds a tag object named otherwise: a renamed ref is refused"
  [ "$(sed -n 's/^type //p' <<<"$header")" = commit ] || die "$v: not a tag of a commit"
  COMMIT=$(sed -n 's/^object //p' <<<"$header")
  [[ $COMMIT =~ $HEX_RE ]] || die "$v: no commit"
  [[ $text == *$'\n-----BEGIN SSH SIGNATURE-----\n'* ]] || die "$v: not signed with an SSH key"
  if ! out=$(g -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$signers" -c gpg.ssh.program=ssh-keygen \
    -c gpg.program=false -c gpg.x509.program=false verify-tag "$obj" 2>&1) ||
    [[ $out != *'Good "git" signature for '* ]]; then
    die "$v: not signed by a key in $signers: $out"
  fi
  text=$(g show "$COMMIT:pyproject.toml") || die "$v: no pyproject.toml"
  [[ $'\n'$text$'\n' == *$'\nversion = "'"${v#v}"$'"\n'* ]] || die "$v: pyproject.toml has another version"
}

# list_paths COMMIT FILE: FILE's paths, as that commit holds it, into LISTED: plain relative
# paths of the commit, one per line; blank lines and # comments are skipped. One git looks them
# all up (#1671) and answers, in order, `TYPE PATH` or `COMMIT:PATH missing`. PATH_RE lets no space
# or newline into a path, so each path is one line there and each answer names its path.
list_paths() {
  local text line i
  local -a answers=()
  text=$(g show "$1:$2" 2>/dev/null) || die "$1 has no $2"
  LISTED=()
  while IFS= read -r line; do
    case $line in '' | '#'*) continue ;; esac
    [[ $line =~ $PATH_RE ]] || die "$2: not a plain relative path: $line"
    LISTED+=("$line")
  done <<EOF
$text
EOF
  [ ${#LISTED[@]} -gt 0 ] || return 0
  text=$(for line in "${LISTED[@]}"; do printf '%s:%s %s\n' "$1" "$line" "$line"; done |
    g cat-file --batch-check='%(objecttype) %(rest)') || die "$2: git cat-file failed"
  [ -z "$text" ] || mapfile -t answers <<<"$text" # no output is no answer, not one empty one
  [ ${#answers[@]} = ${#LISTED[@]} ] ||
    die "$2: git cat-file gave ${#answers[@]} answers for ${#LISTED[@]} paths"
  for i in "${!LISTED[@]}"; do
    line=${LISTED[i]}
    case ${answers[i]} in
      "blob $line" | "tree $line" | "commit $line" | "tag $line") ;;
      *) die "$2: $line is not in the release" ;;
    esac
  done
}

# covers PATH LISTED…: PATH is one of LISTED or lies under one.
covers() {
  local p=$1 q
  shift
  for q; do case $p in "$q" | "$q"/*) return 0 ;; esac; done
  return 1
}

# release_paths COMMIT: the paths of LIST, as that commit holds it, into PATHS. They must cover
# all of workshop/adminserver: deploy.sh, which root runs, the units and rules root installs, and
# LIST itself are always in the reviewed diff. Every file name under them matches FILE_RE, so
# nothing a terminal would hide is in a name (git quotes any other), and none is code Python
# loads in place of a source file or at start-up: no __pycache__/, *.pyc, *.so or *.pth (#436).
release_paths() {
  local need names name
  list_paths "$1" "$LIST"
  PATHS=(${LISTED[@]+"${LISTED[@]}"})
  covers "$SERVER_DIR" ${PATHS[@]+"${PATHS[@]}"} ||
    die "$LIST must list workshop/adminserver (or workshop), deploy.sh included"
  for need in pyproject.toml uv.lock; do
    case " ${PATHS[*]} " in *" $need "*) ;; *) die "$LIST does not list $need" ;; esac
  done
  names=$(g ls-tree -r --name-only --full-tree "$1" -- "${PATHS[@]}") || die "$1: no tree"
  while IFS= read -r name; do
    [[ $name =~ $FILE_RE ]] || die "$name: a file name of other characters than [A-Za-z0-9._@+-]"
    case /$name/ in
      */./* | */../* | */__pycache__/* | *.pyc/ | *.so/ | *.pth/) die "$name: not allowed in a release path" ;;
    esac
  done <<<"$names"
}

# priv_list COMMIT: PRIV_LIST's paths at COMMIT into LISTED, or workshop/adminserver alone for a
# commit without one (before #432), or nothing for none.
priv_list() {
  LISTED=()
  [ -n "$1" ] && [ "$1" != "$EMPTY_TREE" ] || return 0
  LISTED=("$SERVER_DIR")
  ! g cat-file -e "$1:$PRIV_LIST" 2>/dev/null || list_paths "$1" "$PRIV_LIST"
}

# privileged_paths BASE COMMIT: COMMIT's privileged paths into PRIV, BASE's into PRIV_BASE, and
# both into PRIV_ALL, which marks a file P (a path that leaves the list is still read once).
# COMMIT's are release paths or under one (release_paths COMMIT ran first), workshop/adminserver
# among them, so every file there is privileged; a commit without PRIV_LIST after a base with one
# is refused.
privileged_paths() {
  local p
  priv_list "$1"
  PRIV_BASE=(${LISTED[@]+"${LISTED[@]}"})
  if [ -n "$1" ] && g cat-file -e "$1:$PRIV_LIST" 2>/dev/null && ! g cat-file -e "$2:$PRIV_LIST" 2>/dev/null; then
    die "$PRIV_LIST: the base has one, $2 not"
  fi
  priv_list "$2"
  PRIV=(${LISTED[@]+"${LISTED[@]}"})
  covers "$SERVER_DIR" ${PRIV[@]+"${PRIV[@]}"} || die "$PRIV_LIST must list $SERVER_DIR"
  for p in "${PRIV[@]}"; do covers "$p" "${PATHS[@]}" || die "$PRIV_LIST: $p is not a release path"; done
  PRIV_ALL=("${PRIV[@]}" ${PRIV_BASE[@]+"${PRIV_BASE[@]}"})
}

# kinds WHERE: whether each blob of the caller's `ids` is `binary` or `text`, into KINDS by the same
# index: binary has a NUL in its first 8000 bytes, git's own test, whatever .gitattributes say. One
# git reads them all (#1671): for each, in order, a line `ID blob SIZE`, SIZE bytes and a newline.
# `tr` makes each NUL a \001, and each byte that was \001 or is not ASCII a `?`, so that any awk
# counts bytes; awk prints `binary ID` or `text ID` for each blob that came whole, and fails on
# anything else, so also on a submodule's commit, which is no blob. A blob not read is never taken
# for text: it stops the run, which names it by the caller's `paths`, or the list as WHERE.
kinds() {
  local text i n=0
  local -a answers=()
  KINDS=()
  [ ${#ids[@]} -gt 0 ] || return 0
  text=$(printf '%s\n' "${ids[@]}" | g cat-file --batch | tr '\000\001\200-\377' '\001[?*]' | awk '
    left == 0 {
      if (NF != 3 || $2 != "blob" || $3 !~ /^[0-9]+$/) exit 1
      id = $1; left = $3 + 1; at = 0; kind = "text"; next
    }
    {
      nul = index($0, "\001")
      if (nul && at + nul <= 8000) kind = "binary"
      at += length($0) + 1; left -= length($0) + 1
      if (left == 0) print kind, id
    }
    END { if (left != 0) exit 1 }') || die "$COMMIT: git cat-file did not read every file $1"
  [ -z "$text" ] || mapfile -t answers <<<"$text" # no output is no answer, not one empty one
  [ ${#answers[@]} = ${#ids[@]} ] ||
    die "$COMMIT: git cat-file read ${#answers[@]} of the ${#ids[@]} files $1"
  for i in "${!ids[@]}"; do
    case ${answers[n]} in
      "text ${ids[i]}") KINDS[i]=text ;;
      "binary ${ids[i]}") KINDS[i]=binary ;;
      *) die "${paths[i]}: git cat-file read another file in its place" ;;
    esac
    n=$((n + 1))
  done
}

# no_hidden_code: no file of the release paths at COMMIT outside PRIV is binary (#436): what the
# review lists without showing could be code (a pyc, an ELF), so it is refused instead. A submodule
# there is refused too (`kinds`); check_tree refuses any.
no_hidden_code() {
  local id path i
  local -a ids=() paths=()
  g ls-tree -r --full-tree "$COMMIT" -- "${PATHS[@]}" >"$TMP/files" || die "$COMMIT: no tree"
  while read -r _ _ id path; do # MODE TYPE ID PATH
    covers "$path" "${PRIV[@]}" || { ids+=("$id") && paths+=("$path"); }
  done <"$TMP/files"
  kinds "outside $PRIV_LIST"
  for i in "${!ids[@]}"; do
    [ "${KINDS[i]}" = text ] || die "${paths[i]}: a binary file outside $PRIV_LIST"
  done
}

# What the server installs, by blob: `git ls-tree` of the release paths at COMMIT.
tree_of() { g ls-tree -r --full-tree "$COMMIT" -- "${PATHS[@]}"; }
# files_tree: the files host's code at COMMIT (#993), by blob, as tree_of is the server's: the
# SHA-256 of `git ls-tree` of FILES_LIST's paths, as COMMIT holds it, each one there. Recorded in
# deploys.jsonl; the files host's update helper (files-host/update.py) installs only the
# files_tree a request names.
files_tree() {
  list_paths "$COMMIT" "$FILES_LIST"
  [ ${#LISTED[@]} -gt 0 ] || die "$FILES_LIST lists no path"
  g ls-tree -r --full-tree "$COMMIT" -- "${LISTED[@]}" | sha256
}

# Plumbing, text always (-a), no textconv or external diff: no .gitattributes can hide a change.
DIFF=(diff-tree -r -p -a --no-color --no-ext-diff --no-textconv --no-renames --full-index
  --diff-algorithm=myers --indent-heuristic)

# reviewed_diff BASE COMMIT: the release paths' changes since BASE, and whole every path that
# LIST did not hold at BASE, itself or under one it held (all of them when BASE is empty). Its
# SHA-256 is what the deploy records (§1.6). Leaves COMMIT's paths in PATHS, and splits them into
# COMMON, diffed against BASE, and ADDED, against the empty tree.
reviewed_diff() {
  local base=$1 commit=$2 p
  local -a old=()
  COMMON=() ADDED=()
  if [ -n "$base" ] && g cat-file -e "$base:$LIST" 2>/dev/null; then
    release_paths "$base"
    old=("${PATHS[@]}")
  fi
  release_paths "$commit"
  for p in "${PATHS[@]}"; do
    if covers "$p" ${old[@]+"${old[@]}"}; then COMMON+=("$p"); else ADDED+=("$p"); fi
  done
  [ ${#COMMON[@]} -eq 0 ] || g "${DIFF[@]}" "$base" "$commit" -- "${COMMON[@]}"
  [ ${#ADDED[@]} -eq 0 ] || g "${DIFF[@]}" "$EMPTY_TREE" "$commit" -- "${ADDED[@]}"
}

# changed FROM PATH…: append each file of `diff-tree FROM COMMIT -- PATH…` to the arrays F_FROM,
# F_STATUS (A, M, D or T), F_BLOB (the new blob, the old one for a deletion, empty for a
# submodule, which has none), F_ADD and F_DEL (its lines added and removed, text always) and
# F_PATH, in the diff's order.
changed() {
  local from=$1 meta path was mode old new status n=${#F_PATH[@]} rec
  shift
  [ $# -gt 0 ] || return 0
  if ! g diff-tree -r -z --raw --no-renames --full-index "$from" "$COMMIT" -- "$@" >"$TMP/raw" ||
    ! g diff-tree -r -z --numstat -a --no-renames "$from" "$COMMIT" -- "$@" >"$TMP/numstat"; then
    die "git diff-tree failed"
  fi
  while IFS= read -r -d '' meta && IFS= read -r -d '' path; do
    read -r was mode old new status <<<"$meta" # :MODE MODE OLD NEW STATUS
    [ "$status" != D ] || mode=${was#:} new=$old
    [ "$mode" != 160000 ] || new=
    F_FROM+=("$from") F_STATUS+=("$status") F_BLOB+=("$new") F_PATH+=("$path")
  done <"$TMP/raw"
  while IFS= read -r -d '' rec; do
    [ "${rec#*$'\t'*$'\t'}" = "${F_PATH[n]:-}" ] || die "git diff-tree: --raw and --numstat differ"
    F_ADD+=("${rec%%$'\t'*}") rec=${rec#*$'\t'} n=$((n + 1))
    F_DEL+=("${rec%%$'\t'*}")
  done <"$TMP/numstat"
  [ "$n" = ${#F_PATH[@]} ] || die "git diff-tree: --raw and --numstat differ"
}

# uv.lock's packages, for a reader: each changed one, its versions and source, with what a reader
# would check flagged (display only; python3 3.12 or newer, BOOTSTRAP §1). Every name, version,
# source and field from the lock is printed as JSON, so that none can make a line of its own.
LOCK_PY='import json, sys, tomllib
def load(path):  # the lock-level fields, and each name with every entry of it (a lock may hold
    text, found = open(path, "rb").read().decode(), {}  # several versions of one)
    doc = tomllib.loads(text) if text else {}
    for k in doc.get("package", []):
        found.setdefault(k["name"], []).append(k)
    return {key: v for key, v in doc.items() if key != "package"}, found
def source(k):
    s = k.get("source", {})
    return s.get("registry") or ("editable " + s["editable"] if "editable" in s else str(s))
def files(k):
    return sorted((f.get("url", ""), f.get("hash", "")) for f in [k.get("sdist"), *k.get("wheels", [])] if f)
def variants(ks):
    return {(k.get("version", "?"), source(k)): files(k) for k in ks}
def flat(value, at=""):  # {"a": {"b": x}} -> {"a.b": x}
    if not isinstance(value, dict):
        return {at: value}
    return {key: v for n, sub in value.items() for key, v in flat(sub, f"{at}.{n}" if at else n).items()}
def meta(k):  # what else an entry holds: dependencies, markers, groups, metadata
    return flat({key: v for key, v in k.items() if key not in ("name", "version", "source", "sdist", "wheels")})
def fields(a, b, at):  # each field changed, a list by its items
    for key in sorted(a.keys() | b.keys()):
        x, y = a.get(key), b.get(key)
        if x == y:
            continue
        if isinstance(x, list) or isinstance(y, list):
            xs, ys = [json.dumps(i, sort_keys=True) for i in x or []], [json.dumps(i, sort_keys=True) for i in y or []]
            for sign, items, others in (("-", xs, ys), ("+", ys, xs)):
                for item in items:
                    if item not in others:
                        print(f"{at}{json.dumps(key)}: {sign}{item}")
        else:
            print(f"{at}{json.dumps(key)}: {json.dumps(x)} -> {json.dumps(y)}")
(top_old, old), (top_new, new) = load(sys.argv[1]), load(sys.argv[2])
if top_old:
    fields(flat(top_old), flat(top_new), "  (the lock) ")
for name in sorted(old.keys() | new.keys()):
    a, b = variants(old.get(name, [])), variants(new.get(name, []))
    if old.get(name) == new.get(name):
        continue
    ks = new.get(name) or old[name]
    va = ", ".join(json.dumps(v) for v, _ in sorted(a)) or "(new)"
    vb = ", ".join(json.dumps(v) for v, _ in sorted(b)) or "(removed)"
    flags = [why for why, bad in (
        ("SAME VERSION, OTHER FILES", any(a.get(key, f) != f for key, f in b.items())),
        ("NOT FROM PyPI", any(source(k) not in ("https://pypi.org/simple", "editable .") for k in ks)),
        ("A FILE NOT ON files.pythonhosted.org", any(
            not u.startswith("https://files.pythonhosted.org/") for k in ks for u, _ in files(k))),
    ) if bad]
    sources = ", ".join(json.dumps(s) for s in sorted({source(k) for k in ks}))
    print(f"  {json.dumps(name)} {va} -> {vb}  {sources}" + "".join(f"  ** {why}" for why in flags))
    was = {(k.get("version", "?"), source(k)): meta(k) for k in old.get(name, [])}
    now = {(k.get("version", "?"), source(k)): meta(k) for k in new.get(name, [])}
    if not (was and now):
        continue  # a package new or gone: its line above; its dependencies are packages too
    if len(was) == len(now) == 1:  # one entry each side, whatever its version (the project)
        pairs = [(next(iter(was)), next(iter(now)))]
    else:  # each variant with its own, and a variant new or gone against nothing
        pairs = [(key, key) for key in sorted(was.keys() & now.keys())]
        pairs += [(key, None) for key in sorted(was.keys() - now.keys())]
        pairs += [(None, key) for key in sorted(now.keys() - was.keys())]
    for x, y in pairs:
        fields(was.get(x, {}), now.get(y, {}), f"      {json.dumps((y or x)[0])} ")'

# build-constraints.txt's pins, for a reader: each changed one, its versions, with other hashes
# under an unchanged version flagged (display only).
PINS_PY='import re, sys
def load(path):  # each requirement, every line of one name kept, and every hash given it, on
    pins, entry = {}, None  # its own line or the ones after
    for line in open(path, encoding="utf-8"):
        rest = re.sub(r"--hash=\S+|\\\s*$", "", re.sub(r"(^|\s)#.*$", "", line)).strip()
        if rest:  # a requirement; one other than NAME==VERSION is shown as written
            pin = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)", rest)
            entry = (pin.group(2) if pin else "(as written)", [])
            pins.setdefault(pin.group(1).lower() if pin else rest, []).append(entry)
        if entry is not None:
            entry[1].extend(re.findall(r"--hash=(\S+)", line))
    return {key: sorted((v, sorted(h)) for v, h in entries) for key, entries in pins.items()}
old, new = load(sys.argv[1]), load(sys.argv[2])
for name in sorted(old.keys() | new.keys()):
    a, b = old.get(name, []), new.get(name, [])
    if a == b:
        continue
    va, vb = ", ".join(v for v, _ in a) or "(new)", ", ".join(v for v, _ in b) or "(removed)"
    flag = "  ** SAME VERSION, OTHER HASHES" if a and b and va == vb else ""
    print(f"  {name} {va} -> {vb}{flag}")'

# as_data FILE FROM: uv.lock or build-constraints.txt as D32 has it read, FROM..COMMIT: by
# package or by pin, never its hashes, which the tests check and the SHA-256 covers. Fails
# closed: without that summary (no python3 with tomllib, a file it can't read, its error on
# stderr), the file's raw diff is shown in its place, and counted in SHOWN.
as_data() {
  local py=$LOCK_PY what="each package changed (name, versions, source)" n
  [ "$1" = uv.lock ] || py=$PINS_PY what="each pin changed (name, versions)"
  [ "$2" != "$EMPTY_TREE" ] || what=${what/each/every} what=${what/ changed/}
  g show "$2:$1" >"$TMP/data.old" 2>/dev/null || : >"$TMP/data.old"
  g show "$COMMIT:$1" >"$TMP/data.new" 2>/dev/null || : >"$TMP/data.new"
  if python3 -I -c "$py" "$TMP/data.old" "$TMP/data.new" >"$TMP/data.out"; then
    printf '\n%s, %s; not its hashes, which the tests check:\n' "$1" "$what"
    cat -- "$TMP/data.out"
    [ "$2" = "$EMPTY_TREE" ] || printf '  (its raw diff is in the .diff file, which the SHA-256 covers)\n'
  else
    printf '\n%s: no summary (python3 failed; its error went to stderr): its raw diff instead.\n' "$1"
    g "${DIFF[@]}" "$2" "$COMMIT" -- "$1" >"$TMP/data.diff"
    cat -- "$TMP/data.diff"
    n=$(grep -a -c '^diff --git ' "$TMP/data.diff") || true
    SHOWN=$((SHOWN + n))
  fi
}

# review BASE BASE_NAME NAME: what the reviewed diff shows, as paged (§1.6, D31): one line per
# file (P if privileged, its status, its lines added and removed, text or binary, its path); then
# the privileged files' diff, then whole each file privileged at COMMIT but not at BASE (display
# only), then the rest's diff. uv.lock and build-constraints.txt, when privileged, show as their
# packages and pins (as_data, D32), never their hashes. Each file's diff is the reviewed diff's;
# a deleted binary outside the privileged paths is listed, not shown. After reviewed_diff and
# privileged_paths. Names the privileged files changed in CHANGED_PRIV and the newly privileged
# ones in NEWLY; counts in SECTIONS the reviewed diff's per-file sections it lists (two for a
# type change), in SHOWN those it shows.
review() {
  local base=${1:-$EMPTY_TREE} i flag kind a d s add=0 del=0 padd=0 pdel=0 names name
  local -a pb=() pe=() rb=() re=() bins=() newly=() data=() data_from=() ids=() paths=()
  local -A whole=()
  F_FROM=() F_STATUS=() F_BLOB=() F_ADD=() F_DEL=() F_PATH=() CHANGED_PRIV=() NEWLY=() SECTIONS=0 SHOWN=0
  changed "$base" ${COMMON[@]+"${COMMON[@]}"}
  changed "$EMPTY_TREE" ${ADDED[@]+"${ADDED[@]}"}
  paths=(${F_PATH[@]+"${F_PATH[@]}"})
  for i in "${!F_BLOB[@]}"; do [ -z "${F_BLOB[i]}" ] || ids[i]=${F_BLOB[i]}; done
  kinds "of the changes"
  printf 'zab admin release review: %s..%s (%s)\n' "$2" "$3" "$COMMIT"
  printf 'P: privileged (%s): read its diff yourself (DECISIONS D31, D32).\n' "$PRIV_LIST"
  printf 'A: shown whole (new since %s, or to %s), M: changed, D: removed, T: type changed.\n\n' \
    "$2" "$LIST"
  for i in "${!F_PATH[@]}"; do
    flag=' ' kind=${KINDS[i]:-text} a=+${F_ADD[i]} d=-${F_DEL[i]} s=1
    [ "$a" != +- ] || a=- d=- F_ADD[i]=0 F_DEL[i]=0 # numstat's counts of a binary file
    [ "${F_STATUS[i]}" != T ] || s=2                 # git shows a deletion and an addition
    SECTIONS=$((SECTIONS + s)) SHOWN=$((SHOWN + s))
    [ "${F_STATUS[i]}" != A ] || whole[${F_PATH[i]}]=1
    if covers "${F_PATH[i]}" "${PRIV_ALL[@]}"; then
      flag=P padd=$((padd + F_ADD[i])) pdel=$((pdel + F_DEL[i]))
      CHANGED_PRIV+=("${F_STATUS[i]} ${F_PATH[i]}")
      if [[ ${F_PATH[i]} == uv.lock || ${F_PATH[i]} == build-constraints.txt ]]; then
        data+=("${F_PATH[i]}") data_from+=("${F_FROM[i]}") SHOWN=$((SHOWN - s))
      elif [ "${F_FROM[i]}" = "$base" ]; then pb+=("${F_PATH[i]}"); else pe+=("${F_PATH[i]}"); fi
    elif [ "$kind" = binary ]; then
      bins+=("${F_PATH[i]} (blob ${F_BLOB[i]})") SHOWN=$((SHOWN - s))
    elif [ "${F_FROM[i]}" = "$base" ]; then rb+=("${F_PATH[i]}"); else re+=("${F_PATH[i]}"); fi
    add=$((add + F_ADD[i])) del=$((del + F_DEL[i]))
    printf '%s %s %7s %7s  %-6s  %s\n' "$flag" "${F_STATUS[i]}" "$a" "$d" "$kind" "${F_PATH[i]}"
  done
  printf '\n%d files, +%d -%d; %d privileged, +%d -%d.\n' ${#F_PATH[@]} $add $del ${#CHANGED_PRIV[@]} $padd $pdel
  printf '\n==== The privileged files (%d): read every line ====\n' ${#CHANGED_PRIV[@]}
  [ ${#pb[@]} -eq 0 ] || g "${DIFF[@]}" "$base" "$COMMIT" -- "${pb[@]}"
  [ ${#pe[@]} -eq 0 ] || g "${DIFF[@]}" "$EMPTY_TREE" "$COMMIT" -- "${pe[@]}"
  for i in "${!data[@]}"; do as_data "${data[i]}" "${data_from[i]}"; done
  names=$(g ls-tree -r --name-only --full-tree "$COMMIT" -- "${PRIV[@]}") || die "$COMMIT: no tree"
  while IFS= read -r name; do
    [ -z "$name" ] || [ -n "${whole[$name]:-}" ] || covers "$name" ${PRIV_BASE[@]+"${PRIV_BASE[@]}"} ||
      NEWLY+=("$name")
  done <<<"$names"
  printf '\n==== Newly privileged since %s (%d): read them whole once ====\n' "$2" ${#NEWLY[@]}
  # Whole, but what is read as data (D32): uv.lock by package, build-constraints.txt by pin.
  for name in ${NEWLY[@]+"${NEWLY[@]}"}; do
    case $name in uv.lock | build-constraints.txt) ;; *) newly+=("$name") ;; esac
  done
  [ ${#newly[@]} -eq 0 ] || g "${DIFF[@]}" "$EMPTY_TREE" "$COMMIT" -- "${newly[@]}"
  SHOWN=$((SHOWN + ${#newly[@]}))
  for name in build-constraints.txt uv.lock; do
    [[ " ${NEWLY[*]} " != *" $name "* ]] || as_data "$name" "$EMPTY_TREE"
  done
  printf '\n==== The rest (%d files) ====\n' $((${#F_PATH[@]} - ${#CHANGED_PRIV[@]}))
  [ ${#rb[@]} -eq 0 ] || g "${DIFF[@]}" "$base" "$COMMIT" -- "${rb[@]}"
  [ ${#re[@]} -eq 0 ] || g "${DIFF[@]}" "$EMPTY_TREE" "$COMMIT" -- "${re[@]}"
  for i in ${bins[@]+"${bins[@]}"}; do printf 'Binary, not shown: %s\n' "$i"; done
}

# --- the laptop half -------------------------------------------------------------------------

remote() { "$SSH" -- "$HOST" "$1"; }

# base_is_running BASE BASE_COMMIT RUNNING: with --base-signers, a base a retired key may have
# signed is only the release HOST runs, RUNNING, at the commit HOST's own deploy record names for
# it (its last bootstrap or upgrade to it). Any other could hide code from the review (#587).
# Each line read as JSON on its own, by RECORDED_PY: one that isn't (an append a full disk cut
# short, or one a later record joined) is skipped, as the bot's readers skip it (#1422 item 1c;
# #1460's Codex, rounds 1 and 2)
base_is_running() {
  local recorded
  [ "$1" = "$3" ] || die "--base-signers: the base must be $3, which $HOST runs, not $1"
  # its bytes piped whole to the reader: bash would drop a NUL from a variable, and so join a
  # record a NUL damaged into one that reads (#1460's Codex, round 4); a failed read, of the
  # file or by the reader, stops the check (pipefail)
  recorded=$(remote "cat $RP/opt/zab-admin/deploys.jsonl" | python3 -I -c "$RECORDED_PY" "$3") ||
    die "--base-signers: could not read $HOST's deploy record, $RP/opt/zab-admin/deploys.jsonl"
  [[ $recorded =~ $HEX_RE ]] || die "--base-signers: $HOST's deploy record names no commit for $3"
  [ "$recorded" = "$2" ] ||
    die "--base-signers: $3 is $2 here, $recorded in $HOST's deploy record: not the release it runs"
  note "--base-signers: the base, $3, is $2, the commit $HOST's deploy record names for it."
}

# RECORDED_PY RELEASE, the deploy record on stdin: the commit of the last bootstrap or upgrade
# record of RELEASE, each line read as JSON on its own; "" for none, or for one whose commit
# isn't HEX_RE's, checked on the decoded string before anything prints it, so that no escape
# (an encoded newline that bash would strip) passes for a commit (base_is_running; #1460's
# Codex, round 3). Read as the server's upgradehelper.deployed() reads its copy, never otherwise:
# UTF-8 alone, a byte that isn't stopping the check as it stops the server's, and lines as a
# text file splits them; json.loads given bytes would guess UTF-16 or 32, or drop a BOM, and so
# read a record the server skips (round 5). A line holding a `[`, or other than one `{`, is
# skipped before any parse, as deployed() skips it: deploy.sh writes none, and how deep a parse
# can nest differs between Pythons, which would split the two readers (#1460's review, B1)
RECORDED_PY='import io, json, re, sys
found = ""
for line in io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8"):
    if "[" in line or line.count("{") != 1:
        continue
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        continue
    if not isinstance(record, dict) or record.get("version") != sys.argv[1]:
        continue
    if record.get("event") in ("bootstrap", "upgrade"):
        commit = record.get("commit")
        ok = isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit)
        found = commit if ok else ""
print(found)'

# REMOTE_TMP is set only once it has matched remote_tmp_ok: no other value ever reaches `rm`.
# remote_cleanup removes the last run_server's, before another run or at the exit.
remote_cleanup() {
  if [ -n "${REMOTE_TMP:-}" ] && remote_tmp_ok "$REMOTE_TMP"; then remote "rm -rf -- $REMOTE_TMP" || true; fi
  REMOTE_TMP=
}
# Each EXIT trap's first command is an assignment in a `|| :` list: with bash 5.2, when a
# signal (a hangup, Ctrl-C) that ends the shell reaches it after its fork of a command and
# before its wait for it, the trap's first command takes the status of the command cut. A test
# there could go either way, and under `set -e` a command alone would end the trap (#1374;
# Codex round 1 on #1378; #1441 item 3): `|| :` reads that status.
laptop_cleanup() {
  local due=${WHEEL_DUE:-0} || :
  [ "$due" = 0 ] || wheel_left
  remote_cleanup
  rm -rf -- "${TMP:-/nonexistent}"
}
# wheel_left: --with-wheel's run ended before its wheel's own run had returned 0, so the wheel
# may not be placed: whether the deploy itself happened, and the command to paste (WHEEL_CMD).
# After an interrupt or a dropped connection, the server half may still be running, so what HOST
# runs may change after it is read here, and nothing above may say why: the case where HOST does
# not run V says to let that deploy end. The command printed in every case takes the server's
# deploy lock, as a rerun does, so none runs beside a deploy that still runs (#772). After the
# deploy, the wheel's own run records the wheel before it places it, so a run cut or failed
# there leaves it placed and recorded (`Placed …`, then its clean-up failed, say), recorded and
# not placed, or neither, and the command below is right in each: it places and records the
# wheel, or finds it there and says so (#1462 items 24, 27 and 30). The server half is $V's own
# deploy.sh, though: a release before 0.2.27 places the wheel first, so where its record fails,
# or a cut lands between its rename and its record, it leaves the wheel placed and unrecorded,
# which this command doesn't mend (CHANGELOG.md, 0.2.27's upgrade notes).
wheel_left() {
  local now
  if [ "$DEPLOYED" = 1 ]; then
    note "$V is deployed on $HOST; its wheel, $WHEEL, may not be placed, or be recorded and not placed, which !rollout refuses as no wheel. The command below places it, or says it is already there. Once any cause above is fixed, paste:"
  else
    now=$(remote "if [ -L $RP/opt/zab-admin/current ]; then readlink $RP/opt/zab-admin/current; else echo none; fi" \
      2>/dev/null) || now='?'
    if [ "${now##*/}" = "$V" ]; then
      note "$V is current on $HOST, but its deploy did not finish, and its wheel, $WHEEL, was not"
      note "placed. Once its units run, paste:"
    elif [ "$now" != '?' ]; then
      note "When this run ended, $HOST did not run $V, and its wheel was not placed. If its deploy may"
      note "still be running there (an interrupt, a dropped connection), let it end. Then run the same"
      note "deploy again, which places both; if it says $HOST already runs $V, paste:"
    else
      note "$WHEEL was not placed, and $HOST did not say what it runs. If it runs $V, paste:"
    fi
  fi
  note "  $WHEEL_CMD"
}
# The server's temporary directory: exactly what `mktemp -d /tmp/zab-deploy.XXXXXXXXXX` makes.
remote_tmp_ok() {
  local name=${1#"$RP/tmp/zab-deploy."}
  [[ $1 == "$RP/tmp/zab-deploy.$name" && $name =~ ^[A-Za-z0-9]{10}$ ]]
}

# present_diff BASE_NAME BASE_COMMIT NAME: write and hash the reviewed diff, then show the review
# made from it, which is written beside it as shown. The review shows every file of the diff. It
# is written but not shown when PAGE is 0 (--expect-diff-sha256: a diff read already).
present_diff() {
  local file=$OUT/zab-admin-${1:-empty}..$3.diff f n m how
  reviewed_diff "$2" "$COMMIT" >"$file"
  DIFF_SHA=$(sha256 <"$file")
  MANIFEST=$(tree_of | sha256)
  privileged_paths "$2" "$COMMIT"
  no_hidden_code
  review "$2" "${1:-the empty tree}" "$3" >"$TMP/review"
  n=$(grep -a -c '^diff --git ' "$file") || true
  m=$(grep -a -c '^diff --git ' "$TMP/review") || true
  [[ $((n)) == "$SECTIONS" && $((m)) == "$SHOWN" ]] ||
    die "the review lists $SECTIONS of the diff's $((n)) file sections, and shows $((m)) of $SHOWN"
  sanitize <"$TMP/review" >"${file%.diff}.review"
  if [ "$PAGE" = 0 ]; then
    : # laptop_main compares its SHA-256 with the one expected instead
  elif [ -t 1 ] && command -v less >/dev/null; then
    # No input preprocessor (a lesspipe in LESSOPEN), shell escape or editor: secure mode.
    env -u LESSOPEN -u LESSCLOSE LESSSECURE=1 LESS='' less -- "${file%.diff}.review" ||
      true # quitting the pager early is not a refusal
  else
    cat -- "${file%.diff}.review"
  fi
  note "The reviewed diff, ${1:-the empty tree}..$3, is $file"
  note "  SHA-256 $DIFF_SHA; release tree $MANIFEST (${#PATHS[@]} paths of $LIST)"
  how="as shown"
  [ "$PAGE" = 1 ] || how="not paged"
  note "  The review, $how, is ${file%.diff}.review: ${#F_PATH[@]} files, ${#CHANGED_PRIV[@]} privileged"
  for f in ${CHANGED_PRIV[@]+"${CHANGED_PRIV[@]}"}; do note "    P $f"; done
  [ ${#NEWLY[@]} -eq 0 ] || note "  Newly privileged, shown whole once: ${NEWLY[*]}"
}

confirm() {
  local answer
  printf 'Type %s to %s: ' "$V" "$1" >&2
  read -r answer || die "not confirmed"
  [ "$answer" = "$V" ] || die "not confirmed"
}

# run_server PAYLOAD ARG…: copy PAYLOAD over SSH, then run its deploy.sh as root.
run_server() {
  local payload=$1 tty='' t
  shift
  t=$(remote "mktemp -d $RP/tmp/zab-deploy.XXXXXXXXXX") || die "$HOST: no temporary directory"
  remote_tmp_ok "$t" || die "$HOST: unexpected answer to mktemp (a login banner?): $t"
  REMOTE_TMP=$t
  (cd "$payload" && COPYFILE_DISABLE=1 tar -cf - .) | remote "tar --warning=no-unknown-keyword -xf - -C $REMOTE_TMP" ||
    die "$HOST: could not copy the release"
  [ ! -t 0 ] || tty=-t
  "$SSH" ${tty:+"$tty"} -- "$HOST" "sudo bash $REMOTE_TMP/deploy.sh --server $REMOTE_TMP $*"
}

# build_config: COMMIT's pyproject.toml makes the build run hatchling and nothing of the tree's
# (#436): hatchling.build and no backend-path, no [tool.hatch] but the wheel's packages, nothing
# dynamic, so no build hook, metadata hook or version source, no [tool.uv] (its sources would
# replace the pinned backend; uv build also gets --no-sources); and the commit has no hatch.toml.
build_config() {
  local out
  ! g cat-file -e "$COMMIT:hatch.toml" 2>/dev/null || die "$V has a hatch.toml, which hatchling would obey"
  out=$(g show "$COMMIT:pyproject.toml" | python3 -I -c 'import sys, tomllib
d = tomllib.loads(sys.stdin.read())
b, p, h = d.get("build-system", {}), d.get("project", {}), d.get("tool", {}).get("hatch")
bad = [f"build-system.{k}" for k in b if k not in ("requires", "build-backend")]
bad += [] if b.get("build-backend") == "hatchling.build" else ["build-system.build-backend"]
bad += ["project.dynamic"] if "dynamic" in p else []
bad += [] if h in (None, {"build": {"targets": {"wheel": {"packages": ["src/zab"]}}}}) else ["tool.hatch"]
bad += ["tool.uv"] if "uv" in d.get("tool", {}) else []  # [tool.uv.sources] would steer the build
print(" ".join(bad))' 2>&1) || die "--wheel checks pyproject.toml with python3 3.12 or newer: $out"
  [ -z "$out" ] || die "$V: pyproject.toml configures the build beyond hatchling's own: $out"
}

# build_wheel DEST: COMMIT's fleet wheel, built here with the pinned backend, copied into DEST as
# WHEEL; its SHA-256 into WHEEL_SHA.
build_wheel() {
  local dest=$1 src=$TMP/src dist=$TMP/dist var f
  local -a pass=() tree=(pyproject.toml build-constraints.txt src/zab)
  mkdir "$src" "$dist" "$TMP/tmp"
  case $(uv --version 2>/dev/null) in
    "uv $UV_VERSION "*) ;;
    *) note "Note: VERIFY V9 checked uv $UV_VERSION; this is $(uv --version 2>/dev/null || echo 'no uv')." ;;
  esac
  g cat-file -e "$COMMIT:build-constraints.txt" 2>/dev/null || die "$V has no build-constraints.txt"
  build_config
  # Only what the wheel holds and its metadata names, so nothing else of the tree can steer it.
  for f in README.md LICENSE .gitignore; do ! g cat-file -e "$COMMIT:$f" 2>/dev/null || tree+=("$f"); done
  g archive --format=tar "$COMMIT" -- "${tree[@]}" | tar -xf - -C "$src"
  # The tree's .gitattributes apply to `git archive` here (export-subst could write a hook into
  # pyproject.toml): what was unpacked must be the blobs checked above, as on the server.
  check_tree "wheel build's" "$src" "${tree[@]}"
  for var in UV_CACHE_DIR UV_DEFAULT_INDEX UV_OFFLINE; do
    [ -z "${!var:-}" ] || pass+=("$var=${!var}")
  done
  (cd "$src" && env -i PATH="$PATH" HOME="$HOME" TMPDIR="$TMP/tmp" UV_NO_CONFIG=1 ${pass[@]+"${pass[@]}"} \
    uv build -q --wheel --no-sources --build-constraints build-constraints.txt --require-hashes -o "$dist") ||
    die "$V: the wheel did not build with the pinned backend"
  WHEEL=zulip_agent_bridge-${V#v}-py3-none-any.whl
  set -- "$dist"/*.whl
  [[ $# -eq 1 && $1 == "$dist/$WHEEL" ]] || die "expected $WHEEL, got: ${*##*/}"
  cp "$dist/$WHEEL" "$dest/$WHEEL"
  WHEEL_SHA=$(sha256 <"$dest/$WHEEL")
  note "Built $WHEEL with the pinned hatchling: SHA-256 $WHEEL_SHA."
}

laptop_main() {
  local review='' since='' etc='' secrets='' bootstrap=0 downgrade=0 wheel=0 running base=''
  local base_commit='' f expect='' with_wheel=0 what base_signers='' signers plan_wait='' interrupt=''
  OUT=. HOST='' REPO='' V='' TMP='' REMOTE_TMP='' PAGE=1 WHEEL_SHA='' WHEEL_DUE=0 DEPLOYED=0 WHEEL_CMD=''
  SSH=${ZAB_DEPLOY_SSH:-ssh}
  RP=${ZAB_DEPLOY_PREFIX:-} # tests only: the server's paths under a temporary root
  while [ $# -gt 0 ]; do
    case $1 in
      # an empty value is none: never an option silently left as its default (#772)
      --review | --since | --etc | --secrets | --host | --repo | --out | --expect-diff-sha256 | --base-signers | --plan-wait | --interrupt-plans) if [ $# -lt 2 ] || [ -z "$2" ]; then die "$1 needs a value"; fi ;;
    esac
    case $1 in
      --review) review=$2 && shift ;;
      --since) since=$2 && shift ;;
      --etc) etc=$2 && shift ;;
      --secrets) secrets=$2 && shift ;;
      --host) HOST=$2 && shift ;;
      --repo) REPO=$2 && shift ;;
      --out) OUT=$2 && shift ;;
      --bootstrap) bootstrap=1 ;;
      --downgrade) downgrade=1 ;;
      --wheel) wheel=1 ;;
      --expect-diff-sha256)
        [[ $2 =~ $SHA_RE ]] || die "--expect-diff-sha256: not a SHA-256 (64 hex digits): $2"
        expect=$2 && shift
        ;;
      --with-wheel) with_wheel=1 ;;
      --base-signers) base_signers=$2 && shift ;;
      --plan-wait)
        [[ $2 =~ $WAIT_RE ]] || die "--plan-wait: minutes, from 0 to 120: $2"
        plan_wait=$2 && shift
        ;;
      --interrupt-plans)
        [[ $2 =~ $REASON_RE ]] || die "--interrupt-plans: a reason of letters, digits, spaces and ._,:;()#+=/@- (200 at most)"
        interrupt=$2 && shift
        ;;
      -*) die "unknown option $1" ;;
      *) [ -z "$V" ] || die "one release at a time" && V=$1 ;;
    esac
    shift
  done
  [ -n "$REPO" ] || REPO=$(cd "$(dirname "$0")" && git rev-parse --show-toplevel) || die "--repo DIR"
  REPO=$(cd "$REPO" && pwd) || die "--repo $REPO: no such directory" # check_tree runs git from elsewhere
  [[ -n $etc && -f $etc/admin.toml && -f $etc/allowed_signers ]] ||
    die "--etc DIR, with your copies of the server's admin.toml and allowed_signers"
  [ -d "$OUT" ] || die "--out $OUT: no such directory"
  # Absolute from here on: git runs with -C REPO, and resolves a relative path from there.
  etc=$(cd "$etc" && pwd) OUT=$(cd "$OUT" && pwd)
  [ -z "$secrets" ] || [ ! -d "$secrets" ] || secrets=$(cd "$secrets" && pwd)
  TMP=$(mktemp -d)
  trap laptop_cleanup EXIT
  # The base's signers: --etc's, and the retired ones too with --base-signers (#587). The release
  # deployed is verified against --etc's alone, here and on the server.
  signers=$etc/allowed_signers
  if [ -n "$base_signers" ]; then
    [[ -f $base_signers && -s $base_signers ]] || die "--base-signers $base_signers: no such file, or empty"
    { cat -- "$etc/allowed_signers" && printf '\n' && cat -- "$base_signers"; } >"$TMP/base_signers"
    signers=$TMP/base_signers
  fi
  if [ -n "$review" ]; then
    # A host only with --base-signers, whose base the review checks against what HOST runs
    [[ -z $V && (-z $HOST || -n $base_signers) ]] || die "--review takes a commit, not a release or a host"
    [[ -z $expect$plan_wait$interrupt && $with_wheel == 0 ]] ||
      die "--expect-diff-sha256, --with-wheel, --plan-wait and --interrupt-plans go with a deploy, not --review"
    base_commit=
    [ -z "$base_signers" ] || [ -n "$since" ] || die "--base-signers: a review's base is --since's"
    if [ -n "$base_signers" ]; then
      # Checked before you read and sign: a base a retired key signed could hide code (#587).
      [[ $HOST =~ $HOST_RE ]] || die "--base-signers: a review takes --host HOST, to check its base"
      running=$(remote "readlink $RP/opt/zab-admin/current") || die "$HOST: unreachable, or it runs no release"
      [[ $running == "$RP/opt/zab-admin/releases/"* ]] || die "$HOST: current is $running"
      running=${running##*/}
    fi
    if [ -n "$since" ]; then
      verify_tag "$since" "$signers"
      base_commit=$COMMIT
    fi
    [ -z "$base_signers" ] || base_is_running "$since" "$base_commit" "$running"
    COMMIT=$(g rev-parse --verify --quiet "$review^{commit}") || die "$review: no such commit"
    present_diff "$since" "$base_commit" "${COMMIT:0:12}"
    # The commands to paste, in any directory (#468): the tag is the version of the commit's
    # pyproject.toml, as a deploy requires (verify_tag), made in the clone read here. The push
    # is chained behind tag -v: git 2.43's tag -s makes an unsigned tag, exit 0, when it can't
    # sign, so the lines pasted at once never push one (#968).
    local tag repo
    tag=$(g show "$COMMIT:pyproject.toml" 2>/dev/null | sed -n 's/^version = "\(.*\)"$/v\1/p') || true
    printf -v repo %q "$REPO"
    if [[ ! $tag =~ $VERSION_RE ]]; then
      note "No tag command: $COMMIT's pyproject.toml has no single version = \"X.Y.Z\" line"
    elif g rev-parse --verify --quiet "refs/tags/$tag" >/dev/null; then
      note "No tag command: $REPO already has a tag $tag"
    else
      note "Sign it once reviewed, then verify it:"
      note "  git -C $repo tag -s $tag -m \"zab $tag\" $COMMIT"
      note "  git -C $repo tag -v $tag"
      note "Only after the Good line, push it, chained behind tag -v again:"
      note "  git -C $repo tag -v $tag >/dev/null 2>&1 && git -C $repo push origin $tag"
    fi
    return
  fi
  [ -n "$V" ] || die "name the release: deploy.sh --host HOST --etc DIR vX.Y.Z"
  [ -z "$base_signers" ] || [ "$wheel" = 1 ] || [ -n "$expect" ] ||
    die "--base-signers needs --expect-diff-sha256, the SHA-256 of the review you read"
  [[ $HOST =~ $HOST_RE ]] || die "--host HOST"
  local kind commit
  kind=$(release_kind "$etc/admin.toml")
  verify_tag "$V" "$etc/allowed_signers" "$kind"
  commit=$COMMIT
  release_paths "$commit"
  g show "$commit:workshop/adminserver/deploy.sh" | cmp -s - "$0" ||
    note "Note: this deploy.sh is not $V's. The server runs $V's; run $V's here too."
  mkdir "$TMP/payload"
  g show "$commit:workshop/adminserver/deploy.sh" >"$TMP/payload/deploy.sh"
  g bundle create -q "$TMP/payload/release.bundle" "refs/tags/$V"
  if [ "$wheel" = 1 ]; then
    [[ $bootstrap$downgrade$with_wheel == 000 && -z $since$expect$base_signers$plan_wait$interrupt ]] || die "--wheel goes alone"
    build_wheel "$TMP/payload"
    MANIFEST=$(tree_of | sha256)
    confirm "place it on $HOST for !rollout"
    run_server "$TMP/payload" --version "$V" --commit "$commit" --manifest "$MANIFEST" \
      --wheel "$WHEEL" --wheel-sha256 "$WHEEL_SHA"
    return
  fi
  running=$(remote "if [ -L $RP/opt/zab-admin/current ]; then readlink $RP/opt/zab-admin/current; else echo none; fi") ||
    die "$HOST: unreachable"
  if [ "$running" = none ]; then
    running=
    [ "$bootstrap" = 1 ] || die "$HOST runs no release: --bootstrap first"
    [ -z "$base_signers" ] || die "--base-signers: a bootstrap has no base"
    [ -z "$plan_wait$interrupt" ] || die "--plan-wait, --interrupt-plans: a bootstrap has no plan"
    [[ -n $secrets && -d $secrets ]] || die "--bootstrap needs --secrets DIR"
    [ -f "$etc/backup_recipients" ] || die "$etc/backup_recipients: the deployers' backup keys (§1.7)"
  else
    [ "$bootstrap" = 0 ] || die "$HOST already runs $running: deploy without --bootstrap"
    [[ $running == "$RP/opt/zab-admin/releases/"* ]] || die "$HOST: current is $running"
    running=${running##*/}
    [[ $running =~ $VERSION_RE ]] || die "$HOST runs $running, not a release"
    [ "$V" != "$running" ] || die "$HOST already runs $V"
    ! older "$V" "$running" || [ "$downgrade" = 1 ] || die "$V is older than $running, which $HOST runs: --downgrade"
    # A release from before the check (#989), a downgrade's say, runs its own server half, which
    # has none: it would refuse --plan-wait, and never see --interrupt-plans. Its own deploy.sh
    # says whether it has one, by running the module, which the release must then have (#1039).
    local checks=no module=no
    if grep -qE -e "$INFLIGHT_RE" "$TMP/payload/deploy.sh"; then checks=yes; fi
    if g cat-file -e "$commit:src/zab/admin/inflight.py" 2>/dev/null; then module=yes; fi
    [ "$checks$module" != yesno ] || die "$V is broken: its deploy.sh runs zab.admin.inflight (#989), which it lacks, so its server half would refuse every deploy (#1039)"
    [ "$checks$module" != noyes ] || die "$V is broken: it has zab.admin.inflight (#989), which its deploy.sh never runs (#1039)"
    if [ "$checks" = no ]; then
      [ -z "$plan_wait$interrupt" ] || die "$V has no check of the plans in flight (#989): it takes neither --plan-wait nor --interrupt-plans"
      note "Note: $V has no check of the plans in flight (#989): its deploy restarts the bots whatever they apply. Run the running release's check on $HOST first, just before the deploy (BOOTSTRAP §13.4, #1055)."
    fi
  fi
  # A release built on HOST once is used as it is, never built again (the server half's `build`,
  # #1464): a finished marker naming another commit is refused here, before the review and the
  # prompt. Every other refusal of a tree there (no marker, a marker that doesn't read as one) is
  # the server half's, as it reaches `build` (#1464's Codex, round 3). Read only as a regular
  # file, at most 256 bytes, beside its tree: never a FIFO's wait or a link's stream
  local built
  built=$(remote "f=$RP/opt/zab-admin/built/$V r=$RP/opt/zab-admin/releases/$V; if { [ -e \$r ] || [ -L \$r ]; } && [ -f \$f ] && ! [ -L \$f ]; then head -c 256 -- \$f; else echo none; fi") ||
    die "$HOST: unreachable"
  if [[ $built =~ ^([0-9a-f]{40}([0-9a-f]{24})?)\ [0-9a-f]{64}$ ]] && [ "${BASH_REMATCH[1]}" != "$commit" ]; then
    die "$V is built on $HOST from ${BASH_REMATCH[1]}, not $commit: a release once built is never built again, since a unit or a cut run's process may still run from it (#1464). Nothing was deployed. Deploy $V from a clone whose tag $V names ${BASH_REMATCH[1]}; for a server on the published commits, a clone of the public repository, checked as BOOTSTRAP §13.4 (Onto the public repository's commits, step 2) checks one"
  fi
  base=${since:-$running}
  if [ -n "$base" ]; then
    verify_tag "$base" "$signers"
    base_commit=$COMMIT
  fi
  [ -z "$base_signers" ] || base_is_running "$base" "$base_commit" "$running"
  COMMIT=$commit
  # Both before the prompt. With --expect-diff-sha256, nothing to read: the diff is compared
  # first, then the wheel built. Without, the wheel is built first, so that a build that fails
  # stops the deploy before its review is read.
  if [ -n "$expect" ]; then
    PAGE=0
    present_diff "$base" "$base_commit" "$V"
    [ "$DIFF_SHA" = "$expect" ] ||
      die "this deploy's diff has SHA-256 $DIFF_SHA, not $expect, the one you reviewed: nothing was deployed"
    note "  It is the diff you reviewed (--expect-diff-sha256): its review was not paged again."
  fi
  if [ "$with_wheel" = 1 ]; then
    # Its own payload, which never holds the bootstrap's etc/ or secrets/.
    mkdir "$TMP/wheel"
    cp "$TMP/payload/deploy.sh" "$TMP/payload/release.bundle" "$TMP/wheel/"
    build_wheel "$TMP/wheel"
  fi
  [ -n "$expect" ] || present_diff "$base" "$base_commit" "$V"
  if [ -n "$running" ]; then
    for f in admin.toml allowed_signers backup_recipients; do
      remote "cat $RP/etc/zab-admin/$f" >"$TMP/server-$f" 2>/dev/null || : >"$TMP/server-$f"
      [ -f "$etc/$f" ] && cmp -s "$etc/$f" "$TMP/server-$f" && continue
      note "The server's $f differs from $etc/$f (- server, + yours):"
      diff -u "$TMP/server-$f" "$etc/$f" 2>/dev/null | sanitize >&2 || true
    done
  else
    mkdir -p "$TMP/payload/etc/break-glass"
    cp "$etc/admin.toml" "$etc/allowed_signers" "$etc/backup_recipients" "$TMP/payload/etc/"
    [ ! -d "$etc/break-glass" ] || cp -R "$etc/break-glass/." "$TMP/payload/etc/break-glass/"
    cp -R "$secrets" "$TMP/payload/secrets"
  fi
  what="deploy it to $HOST${running:+, which runs $running}"
  [ "$with_wheel" = 0 ] || what+=", and place its wheel for !rollout"
  confirm "$what"
  local -a flags=()
  [ "$bootstrap" = 0 ] || flags+=(--bootstrap)
  [ "$downgrade" = 0 ] || flags+=(--downgrade)
  [ -z "$plan_wait" ] || flags+=(--plan-wait "$plan_wait") # only when given: an older server half has none
  [ -z "$interrupt" ] || printf '%s\n' "$interrupt" >"$TMP/payload/interrupt-plans" # never on a command line
  if [ "$with_wheel" = 1 ]; then # from here until it is placed, any exit says what to run for it
    printf -v WHEEL_CMD '%q ' "$(cd "$(dirname "$0")" && pwd)/${0##*/}" --repo "$REPO" --host "$HOST" \
      --etc "$etc" --wheel "$V"
    WHEEL_DUE=1
  fi
  run_server "$TMP/payload" --version "$V" --commit "$commit" --manifest "$MANIFEST" \
    --base "${base:--}" --diff-sha256 "$DIFF_SHA" ${flags[@]+"${flags[@]}"}
  [ "$with_wheel" = 1 ] || return 0
  DEPLOYED=1
  remote_cleanup # the deploy's directory on the server, before the wheel's
  run_server "$TMP/wheel" --version "$V" --commit "$commit" --manifest "$MANIFEST" \
    --wheel "$WHEEL" --wheel-sha256 "$WHEEL_SHA"
  WHEEL_DUE=0
}

# --- the server half (root) ------------------------------------------------------------------

# Privileged system steps, skipped under ZAB_DEPLOY_PREFIX (the offline tests).
priv() { if [ -n "$PREFIX" ]; then note "(test) skipped: $*"; else "$@"; fi; }
own() { [ -n "$PREFIX" ] || chown "$@"; }
# as_user USER CMD…: CMD as USER, with a clean environment, from "/", in a session of its own
# (no controlling terminal), without the deploy lock's fd 9, and with no_new_privs. stdin is
# /dev/null unless piped.
as_user() {
  local user=$1
  shift
  if [ -n "$PREFIX" ]; then
    setsid -w setpriv --no-new-privs \
      env -i PATH="$PATH" HOME=/nonexistent LANG=C.UTF-8 ${PASS[@]+"${PASS[@]}"} "$@" 9>&-
  else
    # no_new_privs once it is USER: nothing it runs gains privileges through a setuid binary
    setsid -w runuser -u "$user" -- setpriv --no-new-privs \
      env -i PATH=/usr/bin:/bin HOME=/nonexistent LANG=C.UTF-8 "$@" 9>&-
  fi
}
# The release's own admin.toml loader, as zab-build: `python -m zab.admin.config WHAT`.
admin_config() { as_user zab-build "$REL/.venv/bin/python" -I -B -m zab.admin.config --config "$ETC/admin.toml" "$@"; }
# The plans check of the release being deployed, as zab-admin (#989): its check, and server_cleanup's withdrawal (#1337)
inflight() { as_user zab-admin "$REL/.venv/bin/python" -I -B -m zab.admin.inflight --state-dir "$VAR" "$@"; }

# No zab-build process outlives a step: none is left to change a tree that root then checks,
# takes back or removes, or to hold a file open in it. Nothing to do where there are none, or
# no such user yet (a first bootstrap's clean-up before its users).
end_build_processes() {
  local i
  [ -z "$PREFIX" ] || return 0
  id -u zab-build >/dev/null 2>&1 || return 0
  for i in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -u zab-build >/dev/null || return 0
    pkill -KILL -u zab-build || true
    sleep 0.2
  done
  die "zab-build processes survive SIGKILL"
}

server_cleanup() {
  local held=${HELD:-} kept=${KEPT:-} built=${BUILDING:-}${WHEEL_BUILD:-} switched='' || :  # first, as laptop_cleanup's
  [ -z "${REL:-}" ] || [ "$(readlink -- "$OPT/current" || :)" != "$REL" ] || switched=1
  if [ -n "$switched" ] || [ "${PHASE:-}" = switch ]; then # switched, or its rename begun, which a
    BUILDING= # signal to this shell alone can outrun (#1422, N1): its release, current, stays,
    [ -z "$held" ] || KEPT=$held kept=$held held= # and its hold is kept, as from the switch on (#1380's Codex)
    case ${PHASE:-} in # and what is left of the deploy, which a rerun refuses (round 3)
      switch | record) [ -n "$switched" ] || switch_notes
        record_notes && units_notes "$REL/workshop/adminserver" ;;
      units) units_notes "$REL/workshop/adminserver" ;;
      restart) note "$V is installed and $OPT/current points to it, but its units' restart was cut: run on the server:"
        restart_notes "${LEFT[@]}" ;; # those not yet restarted or failed, the bot's left to the last line (round 4; #1422)
    esac
  fi
  # the bots' hold for a restart that never came (#1337): a run stopped before the switch, held set (from the switch on, it is KEPT, which restarted_bot withdraws once the bot restarted, #1356)
  [ "${held:--}" = - ] || inflight --withdraw "$held" || true
  [ -z "$kept" ] || kept_note # a run that stopped after the switch, before the bots restarted (#1356)
  # On every exit, not only while BUILDING is set: admin_config, and a finished release's checks
  # again, run as zab-build after the marker (#1464's review, F1). Only BUILDING is removed: a
  # release with its marker never is (`build`)
  end_build_processes
  [ -z "$built" ] || rm -rf -- "${BUILDING:-/nonexistent}" "${WHEEL_BUILD:-/nonexistent}"
  rm -rf -- "${WORK:-/nonexistent}"
}

# wheel_there NAME: whether releases/wheels holds NAME, a regular file, as deploy.sh places one.
# A look that fails or is killed stops the run: it never reads as "not there", which would let
# the rename below replace the wheel (#1462 item 38). So does a NAME of another kind, a link too:
# its callers read the file to its end, which a link to a device, or a FIFO, may not have
# (#1642's Codex, round 2); and one over WHEEL_MAX bytes, which !rollout's check of a recorded
# wheel refuses unread too: its read would hold the deploy lock for as long as it takes (#1462).
wheel_there() {
  local found again="so it was not read and nothing was changed. Move it aside, out of $VAR/releases/wheels/, then run the same deploy.sh --wheel, or !upgrade-server, again"
  found=$(as_user zab-admin find "$VAR/releases/wheels/" -maxdepth 1 -name "$1" -printf '%y %s') ||
    die "whether $1 is there could not be read, so nothing was placed or recorded. Once the cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again"
  [ -n "$found" ] || return 1
  [[ $found == "f "* ]] || die "$1 is there, and is not a regular file, $again"
  [ "${found#f }" -le "$WHEEL_MAX" ] || die "$1 is there, and is ${found#f } bytes, over the $WHEEL_MAX a check of a wheel reads, $again"
}

# place_wheel NAME FILE SHA: the fleet wheel FILE into releases/wheels as NAME, for !rollout.
# releases/wheels is zab-admin's: it places the wheel itself, and root never works there by
# name. A version's wheel is never replaced. Its record comes first, on disk before the
# rename: no cut, kill or power loss leaves a wheel that no record names, which !rollout would
# take unchecked (#1462 item 24). At worst a record without its wheel, which !rollout refuses as
# no wheel and the same run again places; or, after a power loss, a recorded wheel whose bytes
# didn't reach the disk, which it refuses as damaged. A record that fails stops the run there,
# and so does a SHA that isn't one, before anything: `--build-wheel`'s `$(sha256 …)` that failed
# gives an empty one, which errexit never sees in an argument (#1514's review, round 2). A
# wheel there is compared by its SHA-256, once read: a read that fails compared nothing, and
# never says "other content" (#1462 item 38; #1642's Codex, round 1).
place_wheel() {
  local name=$1 file=$2 sha=$3 f=$VAR/releases/wheels/$1 there
  [[ $sha =~ $SHA_RE ]] || die "$name was not placed: its SHA-256 was not read, so nothing was recorded. Once the cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again: it records the wheel, then places it"
  if wheel_there "$name"; then
    there=$(as_user zab-admin cat -- "$f" | sha256) ||
      die "$name is there, but its SHA-256 could not be read, so it was not compared with this build and nothing was changed. Once the cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again"
    [ "$there" = "$sha" ] || die "$name is there with other content"
    note "$name is already there: SHA-256 $sha."
    return
  fi
  as_user zab-admin tee "$f.new" <"$file" >/dev/null
  as_user zab-admin chmod 0640 "$f.new"
  { record wheel ",\"wheel\":\"$name\",\"sha256\":\"$sha\"" && sync -- "$OPT/deploys.jsonl" "$OPT"; } ||
    die "$name was not placed: $RECORD_OF failed (above). Once its cause is fixed, run the same deploy.sh --wheel, or !upgrade-server, again: it records the wheel, then places it"
  as_user zab-admin mv -f -T -- "$f.new" "$f"
  note "Placed $name for !rollout: SHA-256 $sha."
}

# The fleet wheel the server built, on stdin: a zip whose every member reads back, holding
# zulip-agent-bridge's dist-info for the version in argv[1], pure Python. Run as zab-build (it
# parses what the build wrote), on root's copy (#901's review, B1).
WHEEL_CHECK='import io, sys, zipfile
v = sys.argv[1]
info = f"zulip_agent_bridge-{v}.dist-info/"
with zipfile.ZipFile(io.BytesIO(sys.stdin.buffer.read())) as z:
    meta = z.read(info + "METADATA").decode().splitlines()
    wheel = z.read(info + "WHEEL").decode().splitlines()
    bad = z.testzip()
named = "Name: zulip-agent-bridge" in meta and f"Version: {v}" in meta
sys.exit(bad is not None or not named or "Tag: py3-none-any" not in wheel)'

# server_wheel NAME: COMMIT's fleet wheel NAME, built here as zab-build, for !upgrade-server's
# apply (#569), as --wheel builds it on the laptop: from the wheel's own files alone, each
# checked against its blob before anything runs, under build_config's rules, with the pinned
# backend (build-constraints.txt, --require-hashes, --no-sources) and the server's own pinned
# uv, in WHEEL_BUILD, which no other file of the server's is in. zab-build holds no key; the
# wheel runs on the fleet's VMs, never here. It ends as root's WORK/NAME, checked a wheel.
server_wheel() {
  local name=$1 src dist f
  local -a tree=(pyproject.toml build-constraints.txt src/zab)
  g cat-file -e "$COMMIT:build-constraints.txt" 2>/dev/null || die "$V has no build-constraints.txt"
  build_config
  for f in README.md LICENSE .gitignore; do ! g cat-file -e "$COMMIT:$f" 2>/dev/null || tree+=("$f"); done
  end_build_processes
  WHEEL_BUILD=$OPT/wheel-build src=$OPT/wheel-build/src dist=$OPT/wheel-build/dist
  rm -rf -- "$WHEEL_BUILD"
  install -d -m 0755 "$OPT"
  mkdir -m 0755 "$WHEEL_BUILD"
  own zab-build:zab-build "$WHEEL_BUILD"
  as_user zab-build mkdir "$src" "$dist" "$WHEEL_BUILD/tmp" "$WHEEL_BUILD/cache"
  g archive --format=tar "$COMMIT" -- "${tree[@]}" |
    as_user zab-build tar -xf - -C "$src" --no-same-owner --no-same-permissions
  end_build_processes
  check_tree "wheel build's" "$src" "${tree[@]}"
  as_user zab-build env UV_NO_CONFIG=1 UV_PYTHON_DOWNLOADS=never UV_CACHE_DIR="$WHEEL_BUILD/cache" \
    TMPDIR="$WHEEL_BUILD/tmp" "$UV" build -q --wheel --no-sources --python "$PYTHON" \
    --build-constraints "$src/build-constraints.txt" --require-hashes -o "$dist" "$src" ||
    die "$V: the wheel did not build with the pinned backend"
  end_build_processes
  set -- "$dist"/*.whl
  [[ $# -eq 1 && $1 == "$dist/$name" ]] || die "expected $name, got: ${*##*/}"
  # Root never opens a path of zab-build's (#901's review, B1): a link the build left there would
  # have root read its target, a key say, and place it for the fleet. zab-build copies the wheel
  # into root's WORK, so a link to what zab-build can't read fails; then it must be a wheel.
  [[ -f $1 && ! -L $1 ]] || die "$name, as built, is not a regular file"
  as_user zab-build cat -- "$1" >"$WORK/$name" || die "$name could not be read as zab-build"
  as_user zab-build "$PYTHON" -I -S -c "$WHEEL_CHECK" "${V#v}" <"$WORK/$name" 2>/dev/null ||
    die "$name, as built, is not a wheel of zulip-agent-bridge ${V#v}"
  end_build_processes
}

# uv, pinned by version and by its tarball's SHA-256, reinstalled whenever either changes.
install_uv() {
  local arch sum t
  arch=$(uname -m)
  case $arch in
    aarch64) sum=$UV_SHA256_aarch64 ;;
    x86_64) sum=$UV_SHA256_x86_64 ;;
    *) die "no pinned uv for $arch" ;;
  esac
  if [ "$(cat "$OPT/uv/tarball.sha256" 2>/dev/null)" = "$sum" ]; then
    case $("$UV" --version 2>/dev/null) in "uv $UV_VERSION "*) return ;; esac
  fi
  t=$WORK/uv
  mkdir "$t"
  curl -fsSL --proto '=https' -o "$t/uv.tar.gz" \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$arch-unknown-linux-gnu.tar.gz"
  [ "$(sha256 <"$t/uv.tar.gz")" = "$sum" ] || die "uv $UV_VERSION: wrong SHA-256"
  tar -xzf "$t/uv.tar.gz" -C "$t" --no-same-owner
  install -d -m 0755 "$OPT" "$OPT/uv"
  install -m 0755 "$t/uv-$arch-unknown-linux-gnu/uv" "$UV.new"
  case $("$UV.new" --version 2>/dev/null) in # a version paired with another release's hashes
    "uv $UV_VERSION "*) ;;
    *) rm -f -- "$UV.new" || :; die "uv $UV_VERSION: the pinned tarball holds another version" ;;
  esac
  mv -f -T -- "$UV.new" "$UV"
  printf '%s\n' "$sum" >"$OPT/uv/tarball.sha256"
  chmod 0644 "$OPT/uv/tarball.sha256"
}

# The payload, copied into root's own 0700 WORK before anything reads it, and refused if it holds
# anything but plain files and directories; every later step reads the copy. The secrets then
# leave the SSH user's staging area at once, removed as that user.
take_payload() {
  local staging=$PAYLOAD who=${SUDO_USER:-}
  mkdir "$WORK/payload"
  cp -RP -- "$staging/." "$WORK/payload/"
  [ -z "$(find "$WORK/payload" ! -type f ! -type d -print -quit)" ] ||
    die "the payload holds something other than files and directories"
  PAYLOAD=$WORK/payload
  [ -d "$staging/secrets" ] || return 0
  if [ -z "$PREFIX" ] && [[ $who =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
    runuser -u "$who" -- rm -rf -- "$staging/secrets" || note "Remove $staging/secrets by hand."
  else
    rm -rf -- "$staging/secrets"
  fi
}

# The deployer's copies of the non-secret files of /etc/zab-admin (bootstrap).
install_etc() {
  local f
  install -d -m 0755 "$ETC" "$ETC/break-glass"
  for f in admin.toml allowed_signers backup_recipients; do
    install -m 0644 "$PAYLOAD/etc/$f" "$ETC/$f"
  done
  for f in "$PAYLOAD"/etc/break-glass/*.pub; do
    [ ! -f "$f" ] || install -m 0644 "$f" "$ETC/break-glass/"
  done
}

# install_files SRC: the server's own files from a release's workshop/adminserver (README):
# users, directories, the IMDS rule and the nftables files that keep it through every flush
# (§1.2). Its units are `install_units`'. Nothing is enabled or restarted here.
install_files() {
  local src=$1 f type path mode rest
  # The users and the rule first: nftables.service's drop-in includes imds.nft, which names the
  # users, so a drop-in installed ahead of them would keep the host's own firewall from loading.
  install -D -m 0644 "$src/sysusers.conf" "$PREFIX/etc/sysusers.d/zab-admin.conf"
  priv systemd-sysusers /etc/sysusers.d/zab-admin.conf
  # zab-build may leave no crontab or at job behind to outlive end_build_processes. (With an
  # allow file present, the deny file is ignored and zab-build, not listed there, is refused.)
  for f in "$PREFIX/etc/cron.deny" "$PREFIX/etc/at.deny"; do
    [ -e "$f" ] || install -D -m 0644 /dev/null "$f"
    grep -qx zab-build "$f" && continue
    [ ! -s "$f" ] || [ -z "$(tail -c1 "$f")" ] || printf '\n' >>"$f" # end the last name's line
    printf 'zab-build\n' >>"$f"
  done
  install -D -m 0644 "$src/tmpfiles.conf" "$PREFIX/etc/tmpfiles.d/zab-admin.conf"
  priv systemd-tmpfiles --create /etc/tmpfiles.d/zab-admin.conf
  if [ -n "$PREFIX" ]; then
    while read -r type path mode rest; do
      [ "$type" != d ] || install -d -m "$mode" "$PREFIX$path"
    done <"$src/tmpfiles.conf"
  fi
  for f in imds.nft nftables-imds.nft nftables-stop-imds.nft; do
    install -D -m 0644 "$src/$f" "$ETC/$f"
  done
}

# install_units SRC: the units, sockets and drop-ins of a release's workshop/adminserver, then a
# daemon-reload. After install_files, whose users and rule nftables.service's drop-in names. On
# an upgrade only once `current` is the new release (#348): a deploy that fails before leaves
# the running release's units in place, and loaded.
install_units() {
  local src=$1 f d
  # Each failure returns: after the switch this runs under `||`, where set -e is off.
  for f in "$src"/*.service "$src"/*.socket "$src"/*.path; do
    install -D -m 0644 "$f" "$SYSTEMD/${f##*/}" || return 1
  done
  # needrestart restarts no zab unit: the bots take an update up at a quiet moment (ADMIN §1.9).
  # With the units, after the switch: a deploy that fails before leaves the running release's
  # restarts as they were, needrestart's for a release without the bots' round.
  install -D -m 0644 "$src/needrestart.conf" "$PREFIX/etc/needrestart/conf.d/zab.conf" || return 1
  for d in "$src"/*.service.d; do
    for f in "$d"/*.conf; do install -D -m 0644 "$f" "$SYSTEMD/${d##*/}/${f##*/}" || return 1; done
  done
  priv systemctl daemon-reload
}

# kept_note: from the switch on, this deploy's hold is kept, to its time, for the bots' restart
# (#1356). At a run that stops before it, its last line gives the one command that ends it: the
# check, which takes this deploy's hold over with no gap (--replace, never a withdrawal first) or
# refuses while no bot runs to hold it, then the restart, safe whenever pasted, decided by the
# bot's own answer, never by a read here (#1380's review, round 1; #1422). KEPT "-" is a deploy
# with --interrupt-plans, which holds nothing: the check and the restart alone, since a restart
# of the bot made later would cut what was approved since the deploy, which its reason never
# named (#1422, N4)
kept_note() {
  local m=zab.admin.inflight by # by a name: this line is no run of the check (INFLIGHT_RE)
  if [ "$KEPT" = - ]; then
    note "The bots' restart is left to you: once the deploy is finished as the lines above say, run on the server: sudo -u zab-admin $OPT/current/.venv/bin/python -I -B -m $m --hold --wait 900 >/dev/null && sudo systemctl restart zab-admin-bot.service"
    return
  fi
  by=$(date -u -d "@${HELD_BY:-0}" +%H:%MZ) || by=unknown
  note "The bots' restart is left to you (this deploy's hold, if it still stands, ends at its time, not before $by, or with this command): once the deploy is finished as the lines above say, run on the server: sudo -u zab-admin $OPT/current/.venv/bin/python -I -B -m $m --hold --replace $KEPT --wait 900 >/dev/null && sudo systemctl restart zab-admin-bot.service"
}

# restarted_bot: the bot has restarted, so this deploy's hold is done: a request its stop left
# (a SIGKILL) goes now, by its ID, before the other units restart (#1337, #1356)
restarted_bot() {
  local s
  local -a left=()
  for s in ${LEFT[@]+"${LEFT[@]}"}; do [ "$s" = zab-admin-bot.service ] || left+=("$s"); done
  LEFT=(${left[@]+"${left[@]}"}) # the bot is done: no signal's line names it again (Codex)
  [ "${KEPT:--}" = - ] || inflight --withdraw "$KEPT" || true
  KEPT=
}

# units_failed SRC: the units of SRC, the release now current and recorded, failed to install.
# Like a unit that fails to start, that is an operational fault, and a rerun of $V is refused,
# so name the commands that finish the job: the same files, the reload, then what `restart`
# does (#350's review).
units_failed() {
  PHASE= # its own lines, not the clean-up's too (#1380's Codex, round 3)
  units_notes "$1"
  exit 1
}

# units_notes SRC: the commands that install SRC's units and restart them. In-band, the bot has
# restarted itself before they run, on its old unit: the last is its restart, checked, after the
# reload (#1422; #1380's Codex at e32bbabd)
units_notes() {
  local src=$1 f d m=zab.admin.inflight # by a name: no run of the check (INFLIGHT_RE)
  local -a again=(zab-admin-imds.service)
  [ -z "$CONSOLE_HOST" ] || again+=(caddy.service)
  again+=("${SERVICES[@]}")
  note "$V is installed and $OPT/current points to it, but its units were not installed (above)."
  note "Fix the cause, then run on the server:"
  for f in "$src"/*.service "$src"/*.socket "$src"/*.path; do note "  sudo install -D -m 0644 $f $SYSTEMD/${f##*/}"; done
  for d in "$src"/*.service.d; do
    for f in "$d"/*.conf; do note "  sudo install -D -m 0644 $f $SYSTEMD/${d##*/}/${f##*/}"; done
  done
  note "  sudo install -D -m 0644 $src/needrestart.conf /etc/needrestart/conf.d/zab.conf"
  note "  sudo systemctl daemon-reload"
  restart_notes "${again[@]}"
  [ -z "$IN_BAND" ] || note "  sudo -u zab-admin $OPT/current/.venv/bin/python -I -B -m $m --hold --wait 900 >/dev/null && sudo systemctl restart zab-admin-bot.service"
}

# restart_notes UNIT...: what `restart` does to UNIT..., as lines to run: their enable (but the
# IMDS rule's, which it never enables), their restart (but_the_bot), then the stop of a socket's
# own service (#1422 item 1b); and where the bot's is the last line's, a line that says so (item 4)
restart_notes() {
  local s
  local -a enable=() stop=()
  for s in "$@"; do
    [ "$s" = zab-admin-imds.service ] || enable+=("$s")
    ! stops_service "$s" || stop+=("${s%.socket}.service")
  done
  [ ${#enable[@]} = 0 ] || note "  sudo systemctl enable ${enable[*]}"
  but_the_bot "$@"
  [ ${#stop[@]} = 0 ] || note "  sudo systemctl stop ${stop[*]}"
  case " $* " in
    *" zab-admin-bot.service "*) [ -z "${KEPT:-}" ] || note "The last line below restarts zab-admin-bot.service, after its check." ;;
  esac
}

# but_the_bot UNIT...: their restart, the bot's left to the last line while this deploy kept a
# hold (kept_note), which restarts it after a check (#1380's Codex, round 3), or ran with
# --interrupt-plans (KEPT "-", #1422), and left out in-band, where the bot restarts itself once
# it has posted the result (#569); at a bootstrap, the bot's start, never a restart
but_the_bot() {
  local s start=''
  local -a units=()
  for s in "$@"; do
    if [ "$s" = zab-admin-bot.service ] && [ -n "${KEPT:-}${IN_BAND:-}" ]; then continue; fi
    if [ "$s" = zab-admin-bot.service ] && [ -n "${BOOTING:-}" ]; then start=1 && continue; fi
    units+=("$s")
  done
  [ ${#units[@]} = 0 ] || note "  sudo systemctl restart ${units[*]}"
  # a bootstrap's bot: started if it is down, left alone if it runs since (#1456's Codex, round 4)
  [ -z "$start" ] || note "  sudo systemctl start zab-admin-bot.service"
}

imds_active() {
  local loaded=1
  if [ -n "$PREFIX" ]; then # the tests: a stand-in says whether it is loaded (ZAB_DEPLOY_IMDS)
    [ -z "${ZAB_DEPLOY_IMDS:-}" ] || "$ZAB_DEPLOY_IMDS" || loaded=0
  elif ! systemctl is-active --quiet zab-admin-imds.service || ! nft list table inet zab_imds >/dev/null; then
    loaded=0
  fi
  [ "$loaded" = 1 ] || die "zab-admin-imds.service is not active: the console, Caddy and zab-build could reach the role"
}

# A release once finished is never removed or built again (#1464): a unit started from it, a root
# helper that resolved `current` to it, or a cut run's child may still import from it, by its real
# path, after `current` has moved, and a build in place would put files the build's user wrote
# under them. Its marker, BUILT/V, says it is finished: root's, in a directory of its own outside
# the tree (which the build's user writes before the takeback) and outside releases/ (which every
# reader of releases/ lists), holding the commit and the manifest, written once the tree is taken
# back and checked. `build` never removes an existing tree or marker on its own: it reuses a tree
# whose marker names this commit and manifest, and refuses anything else there, removing nothing
# (#1464's Codex, round 3; its decision, 7607138771; its review, N5). Nothing but `build` writes
# the marker. The laptop half and the upgrade's plan helper read it to refuse early one case: a
# finished marker naming another commit.
#
# release_state REL: how `build` finds REL and its marker, into FOUND: "none" (no tree, no
# marker), "finished" (the marker of this commit and manifest, REL a directory), "other C" (the
# marker of commit C), or "broken WHY": a marker with no tree (the run's own clean-up never
# leaves one, since the marker comes after BUILDING is cleared, so its tree went by hand, and
# something may still import from that path); a tree with no marker (a build cut before its end,
# or a tree an older deploy.sh built, which a unit may run from); a marker that doesn't read as
# one; REL a link or no directory
release_state() {
  local rel=$1 mark=$BUILT/$V text=''
  if ! [ -e "$rel" ] && ! [ -L "$rel" ]; then
    if ! [ -e "$mark" ] && ! [ -L "$mark" ]; then FOUND=none
    else FOUND="broken $mark names a release that isn't here: removed by hand, while something may still import from that path"; fi
    return
  fi
  if ! [ -e "$mark" ] && ! [ -L "$mark" ]; then
    FOUND="broken $rel has no marker: a build cut before its end, or a tree an older deploy.sh built, which a unit may run from"
    return
  fi
  # one line, whole, byte for byte: bash drops a NUL and the newlines at the end of what it reads,
  # so the file must be exactly what was read and one newline (#1464's Codex, round 2)
  if [ -L "$mark" ] || [ ! -f "$mark" ] || ! text=$(<"$mark") || ! printf '%s\n' "$text" | cmp -s -- - "$mark"; then
    FOUND="broken $mark does not read as a marker" && return
  fi
  [[ $text =~ ^([0-9a-f]{40}([0-9a-f]{24})?)\ [0-9a-f]{64}$ ]] ||
    { FOUND="broken $mark does not read as a commit and a manifest" && return; }
  if [ -L "$rel" ] || [ ! -d "$rel" ]; then FOUND="broken $rel is not a directory" && return; fi
  if [ "${BASH_REMATCH[1]}" != "$COMMIT" ]; then FOUND="other ${BASH_REMATCH[1]}"
  elif [ "$text" = "$COMMIT $MANIFEST" ]; then FOUND=finished
  else FOUND="broken $mark names $COMMIT with another manifest than $MANIFEST"; fi
}

# set_mark TEXT: V's marker becomes TEXT, whole or not at all (#1464)
set_mark() {
  printf '%s\n' "$1" >"$BUILT/$V.new"
  chmod 0644 "$BUILT/$V.new"
  mv -f -T -- "$BUILT/$V.new" "$BUILT/$V"
}

# tree_is_roots REL: nothing under REL, its venv included (which check_tree skips), is another
# user's than root's, nor, links aside, writable by its group or others (#1464's review, C2)
tree_is_roots() {
  local uid=0 odd
  [ -z "$PREFIX" ] || uid=$(id -u) # the tests: their own user's, as `own` skips the chown
  odd=$(find "$1" \( ! -uid "$uid" -o ! -type l -perm /022 \) -print -quit) || odd="$1 (unreadable)"
  [ -z "$odd" ] || die "$odd is not root's alone, as a finished release is: nothing was deployed. Stop there, and change nothing under $OPT by hand (BOOTSTRAP §13.4, #1464)"
}

# release_checks REL: after the takeback, and before a finished release is used again: the tree
# outside the venv is the commit's blobs and modes, the venv imports the release's own src/, and
# the self-checks pass (admin.toml with the release's strict loader, which a downgrade relies on,
# and the imports the units need), as zab-build, which can't write the root-owned tree
release_checks() {
  local rel=$1 py=$1/.venv/bin/python
  check_tree built "$rel" "${PATHS[@]}"
  as_user zab-build "$py" -I -B -c 'import sys, zab; sys.exit(zab.__file__ != sys.argv[1])' \
    "$rel/src/zab/__init__.py" || die "$V: the venv does not import the release's own src/"
  # The release's own self-check, always: admin.toml with the strict loader, and the imports the
  # units need (the starter's boto3 among them), from this tree and venv only.
  as_user zab-build "$py" -I -B -m zab.admin selfcheck --config "$ETC/admin.toml" ||
    die "$V: selfcheck failed (above), on $ETC/admin.toml"
  # The waker's (#348): every module of its closure, the lazy ones included, from this tree.
  as_user zab-build "$py" -I -B -m zab.waker selfcheck ||
    die "$V: the waker's modules did not import (above)"
  # The archive check's (#374), as its unit runs it: a small archive re-packed in memory.
  as_user zab-build "$py" -I -S -B "$rel/workshop/admin/archive_check.py" selfcheck ||
    die "$V: the archive check's selfcheck failed (above)"
  end_build_processes
}

# build REL: the release at its final path, as zab-build: the tree from git, checked against the
# commit blob by blob before anything runs; third-party wheels from uv.lock with their hashes and
# no build; a .pth naming REL/src. Then, with no zab-build process left, root takes the tree back,
# checks it (release_checks) and marks it finished. A finished release of this commit is used as
# it is, never built again; anything else there is refused, and nothing removed (#1464).
build() {
  local rel=$1 py=$1/.venv/bin/python site
  local -a env=(UV_NO_CONFIG=1 UV_PYTHON_DOWNLOADS=never UV_CACHE_DIR="$rel/.uv-cache")
  end_build_processes
  release_state "$rel"
  case $FOUND in
    finished) # not a build: a failure from here on leaves it, as anything may run from it
      tree_is_roots "$rel"
      note "Using the finished install of $V, $COMMIT, as it is: a release once built is never built again (#1464)."
      release_checks "$rel"
      return ;;
    other\ *)
      die "$V is built here from ${FOUND#other }, not $COMMIT: a release once built is never built again, since a unit or a cut run's process may still run from it (#1464). Nothing was deployed. Deploy $V from a clone whose tag $V names ${FOUND#other }; for a server on the published commits, a clone of the public repository, checked as BOOTSTRAP §13.4 (Onto the public repository's commits, step 2) checks one" ;;
    broken\ *)
      die "${FOUND#broken }: nothing was deployed. Stop there, and change nothing under $OPT by hand (BOOTSTRAP §13.4, #1464)" ;;
  esac
  install -d -m 0755 "$OPT/releases" "$BUILT"
  mkdir -m 0755 "$rel"
  BUILDING=$rel
  own zab-build:zab-build "$rel"
  g archive --format=tar "$COMMIT" -- "${PATHS[@]}" |
    as_user zab-build tar -xf - -C "$rel" --no-same-owner --no-same-permissions
  end_build_processes
  check_tree unpacked "$rel" "${PATHS[@]}"
  as_user zab-build env "${env[@]}" "$UV" export -q --frozen --only-group admin --no-emit-project \
    --no-header --format requirements.txt --project "$rel" -o "$rel/.requirements.txt"
  as_user zab-build env "${env[@]}" "$UV" venv -q --python "$PYTHON" "$rel/.venv"
  as_user zab-build env "${env[@]}" "$UV" pip install -q --python "$py" --require-hashes --no-deps \
    --no-build -r "$rel/.requirements.txt" || die "$V: the admin group's wheels did not install"
  site=$(as_user zab-build "$py" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
  [[ $site == "$rel/.venv/"* ]] || die "unexpected site-packages $site"
  printf '%s\n' "$rel/src" | as_user zab-build tee "$site/zab-release.pth" >/dev/null
  as_user zab-build rm -rf -- "$rel/.uv-cache"
  # Root acts on the tree only once no zab-build process can change it: the top first, then the
  # rest, without following links (-P, the default of -R).
  end_build_processes
  own root:root "$rel"
  own -R -P root:root "$rel"
  chmod -R u=rwX,go=rX "$rel"
  release_checks "$rel"
  # Finished. BUILDING goes first: cut before the marker, the tree stays, unmarked, which the run
  # again refuses; cut after it, finished. Never the marker with BUILDING set, which the clean-up
  # would then remove under it (#1464's Codex, round 1)
  BUILDING=
  set_mark "$COMMIT $MANIFEST"
}

# check_tree WHICH DIR PATH…: the files under DIR, but the venv, are exactly the blobs and modes the
# commit gives PATH…, nothing more and nothing less, no link, no other kind of file. Run right
# after every unpacking, before anything there is installed or run, and again after the build.
# The repository's info/attributes keeps `git archive` from converting anything; this checks it.
# One git hashes the files (#1671), named as its arguments, and prints an ID a line, in order. A file
# without an ID differs from the commit's, and so does the line that a failure or a wrong count adds.
check_tree() {
  local which=$1 dir=$2 want got f mode out i
  local -a files=() modes=() paths=() ids=()
  shift 2
  want=$(g ls-tree -r --full-tree "$COMMIT" -- "$@" | awk -F'\t' '{ split($1, m, " "); print m[1], m[3], $2 }' | sort)
  got=$(cd "$dir" && find . \( -path ./.venv -o -path ./.requirements.txt \) -prune -o ! -type d -print |
    sort | {
      while IFS= read -r f; do
        f=${f#./}
        if [ -L "$f" ] || [ ! -f "$f" ]; then echo "not a file: $f"; continue; fi
        mode=100644
        [ ! -x "$f" ] || mode=100755
        files+=("$f") modes+=("$mode") paths+=("$dir/$f")
      done
      out=$(g hash-object --no-filters -- ${paths[@]+"${paths[@]}"}) || echo "git hash-object failed"
      mapfile -t ids <<<"$out"
      [ ${#ids[@]} = ${#files[@]} ] || echo "git hash-object: ${#ids[@]} IDs for ${#files[@]} files"
      for i in "${!files[@]}"; do echo "${modes[i]} ${ids[i]:-} ${files[i]}"; done
    } | sort)
  [ "$want" = "$got" ] || die "the $which tree differs from $V's blobs: $(diff <(echo "$want") <(echo "$got") | head -5)"
}

# switch_notes: the clean-up's lines when a signal came during the switch, before the rename
# was read done (PHASE=switch): bash 5.2 runs the EXIT trap at once on TERM or HUP, without
# waiting for the foreground `mv`, so `current` may name either release (#1422, N1). Read under
# the deploy lock, which the `mv` holds too (fd 9), `current` is the rename's final word; and
# where it was not switched, a hold kept is withdrawn by the target's own check, never by the
# old release's, which may lack the check or its --withdraw (#1456's Codex, round 1)
switch_notes() {
  local m=zab.admin.inflight # by a name: no run of the check (INFLIGHT_RE)
  note "The switch of $OPT/current to $V was cut by a signal, and may have gone or not: see which on the server, once the cut run has ended: sudo flock $PREFIX/run/zab-admin-deploy.lock readlink $OPT/current"
  note "If it names $REL, finish the deploy with the lines below, the last one included."
  local done="the steps before the switch have run, the server's system files and Caddyfile, and at a bootstrap its secrets and fleet key, as deploying it again runs them" # (#1456's Codex, round 2)
  if [ -n "${KEPT:-}" ] && [ "$KEPT" != - ]; then
    note "Otherwise $OPT/current did not switch, and $V is not current ($done): run this alone, not the lines below, to end this deploy's hold, then deploy $V again: sudo -u zab-admin $REL/.venv/bin/python -I -B -m $m --withdraw $KEPT"
  else
    note "Otherwise $OPT/current did not switch, and $V is not current ($done): deploy it again, and run none of the lines below."
  fi
}

# Point current at REL: a new symlink renamed over the old one, so there is always a current.
# PHASE=switch for the rename alone: a failure before it, or of it, is one before the switch,
# and only a rename a signal cut leaves `current` unknown (#1422, N1; #1456's Codex, round 4).
# An `mv` that fails after its rename went (one killed alone, by its PID or the OOM killer)
# keeps the phase: `current` names REL, and the clean-up gives the rest (#1456's review, N1)
switch() {
  rm -f -- "$OPT/current.new"
  ln -s "$1" "$OPT/current.new"
  PHASE=switch
  mv -T -- "$OPT/current.new" "$OPT/current" || { [ "$(readlink -- "$OPT/current" || :)" = "$1" ] || PHASE=; return 1; }
  BUILDING=
}

# The server's files and the Caddyfile, with the console's host, validated before it replaces the
# old one: from the release being installed, REL.
install_system() {
  local src=$REL/workshop/adminserver
  install_files "$src"
  CONSOLE_HOST=$(admin_config console-host)
  if [ -n "$CONSOLE_HOST" ]; then
    [[ $CONSOLE_HOST =~ ^[a-z0-9.-]+(:[0-9]{1,5})?$ ]] || die "console host $CONSOLE_HOST"
    install -d -m 0755 "$CADDY"
    sed "s/<CONSOLE_HOST>/$CONSOLE_HOST/g" "$src/Caddyfile" >"$CADDY/Caddyfile.new"
    chmod 0644 "$CADDY/Caddyfile.new"
    priv caddy validate --config "$CADDY/Caddyfile.new" --adapter caddyfile
    mv -f -- "$CADDY/Caddyfile.new" "$CADDY/Caddyfile"
  else
    note "admin.toml has no console_url: Caddy is left as it is."
  fi
}

# The secrets named by admin.toml, and the two every server has, from --secrets (bootstrap).
install_secrets() {
  local path rel f paths
  local -a want=(provisioner.zuliprc github-token)
  paths=$(admin_config zuliprcs)
  for path in $paths; do
    [[ $path == /etc/zab-admin/secrets/* && ${path#/etc/zab-admin/secrets/} =~ $PATH_RE ]] ||
      die "admin.toml: zuliprc $path"
    want+=("${path#/etc/zab-admin/secrets/}")
  done
  for rel in "${want[@]}"; do
    [ -f "$PAYLOAD/secrets/$rel" ] || die "--secrets has no $rel"
  done
  for rel in "${want[@]}"; do
    install -d -m 0750 "$(dirname "$ETC/secrets/$rel")"
    own root:zab-admin "$(dirname "$ETC/secrets/$rel")"
    install -m 0640 "$PAYLOAD/secrets/$rel" "$ETC/secrets/$rel"
    own root:zab-admin "$ETC/secrets/$rel"
  done
  (cd "$PAYLOAD/secrets" && find . -type f) | while IFS= read -r f; do
    case " ${want[*]} " in *" ${f#./} "*) ;; *) note "Ignored: --secrets has ${f#./}, which nothing names." ;; esac
  done
}

# The fleet key, generated here and never copied off (§5), and one EC2 key pair from it per
# workshop, tagged with its scope at creation, imported by zab-admin with the role (bootstrap).
fleet_key() {
  local key=$VAR/.ssh/id_ed25519 name region key_name tags pairs t
  local -a args
  as_user zab-admin test -e "$key" ||
    as_user zab-admin ssh-keygen -q -t ed25519 -N '' -C "zab-admin@$(hostname -s)" -f "$key"
  pairs=$(admin_config key-pairs)
  while read -r name region key_name tags; do
    [ -n "$name" ] || continue
    args=(--region "$region" --key-name "$key_name" --public-key "$key.pub")
    for t in $tags; do args+=(--tag "$t"); done
    if [ -n "$PREFIX" ]; then
      note "(test) skipped: import_key_pair.py ${args[*]}"
    else
      # -E -s, not -I: the script imports aws_common from its own (root-owned) directory
      as_user zab-admin "$REL/.venv/bin/python" -E -s -B "$REL/workshop/aws/import_key_pair.py" \
        "${args[@]}" || die "$name: the key pair was not imported (README: importing a key pair)"
    fi
  done <<<"$pairs"
}

# systemctl, for the restarts. The tests may name a stub (ZAB_DEPLOY_SYSTEMCTL, prefix mode only).
unit_ctl() {
  if [ -z "$PREFIX" ]; then
    systemctl "$@"
  elif [ -n "${ZAB_DEPLOY_SYSTEMCTL:-}" ]; then
    "$ZAB_DEPLOY_SYSTEMCTL" "$@"
  else
    note "(test) skipped: systemctl $*"
  fi
}

# Restart the IMDS rule, Caddy (with a console host) and SERVICES. Every unit is tried; those
# that don't start are named, with the command that retries them, and the run fails. The
# release is installed and current by then: what remains is to fix the cause and restart.
restart() {
  local s i
  local -a units=(zab-admin-imds.service) failed=()
  [ -z "$CONSOLE_HOST" ] || units+=(caddy.service)
  units+=("${SERVICES[@]}")
  LEFT=("${units[@]}") PHASE=restart # every unit left, before the clean-up can read them (review N2)
  for i in "${!units[@]}"; do # this one on, and those that failed: for a signal's clean-up (round 4; #1422)
    s=${units[$i]} LEFT=(${failed[@]+"${failed[@]}"} "${units[@]:$i}")
    if [ -n "$IN_BAND" ] && [ "$s" = zab-admin-bot.service ]; then
      unit_ctl enable "$s" || failed+=("$s") # in-band: the bot restarts itself (#569)
      continue
    fi
    if { [ "$s" = zab-admin-imds.service ] || unit_ctl enable "$s"; } && unit_ctl restart "$s" &&
      { ! stops_service "$s" || unit_ctl stop "${s%.socket}.service"; }; then
      [ "$s" != zab-admin-bot.service ] || restarted_bot
      continue
    fi
    failed+=("$s")
  done
  PHASE='' LEFT=() # its own lines below, if any, not the clean-up's too
  if [ ${#failed[@]} -gt 0 ]; then
    note "$V is installed and $OPT/current points to it, but these units did not start: ${failed[*]}"
    note "Find the cause (journalctl -u ${failed[0]}), fix it, then run on the server:"
    restart_notes "${failed[@]}"
    exit 1
  fi
  imds_active
}

# One line per change in /opt/zab-admin/deploys.jsonl (root 0644); the bot copies it into the
# audit log's chain as an `upgrade` record (PR 9). Every value has passed a pattern; files_tree
# (#993) is the files host's code, which `!upgrade-files` will hold the files host to.
# record_line KIND EXTRA: the record, in RECORD, made before the switch, so that a run that stops
# after it can still give it (#1380's Codex, round 3); and what it records, in RECORD_OF, for its
# lines (#1422 item 1d). A wheel's is written before the wheel is placed (`place_wheel`): what
# it records is true then and after, the bytes !rollout takes for that version (#1462 item 24).
# A wheel's runs where errexit is off (`place_wheel`'s `||`): `record` checks the RECORD it
# made, whatever failed here; RECORD_OF is set first, so that the line a failure prints names it
# (#1514's Codex, round 2; #1462 item 36)
record_line() {
  local who=${SUDO_USER:-root}
  [[ $who =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || who=unknown
  RECORD_OF="$V is current"
  [ "$1" != wheel ] || RECORD_OF="its record, the SHA-256 that !rollout takes for $V's fleet wheel," # no switch (item 1d)
  RECORD=$(printf '{"ts":"%s","event":"%s","version":"%s","commit":"%s","tree":"%s","files_tree":"%s","deployer":"%s"%s}' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1" "$V" "$COMMIT" "$MANIFEST" "$FILES_TREE" "$who" "$2")
}
# Every append ends a last line that has no end first, a cut append's (a full disk): its bytes
# stay one line, never joined to the record after it: one the JSON readers skip, unless it is a
# whole record that lost only its newline (BOOTSTRAP's hand reads may take a cut one as the last
# match, then find no commit) (#1422 item 1c, by 7567389182; #1460's review, B2). Under the
# deploy lock, as every append is, the repair's too (record_notes). A wheel's that fails gives
# no line to run by hand here: the wheel is then not placed, and `place_wheel` says to run it
# again, which records it anew (#1462 item 24).
record() { # [KIND EXTRA]: RECORD, made here if given (a wheel's), else before the switch
  local end=$'\n' last # unless the file is empty, or its last byte is read and is a newline,
  [ $# = 0 ] || record_line "$@" # by its value (10), never by bash, which drops a NUL: a read
  if [ ! -s "$OPT/deploys.jsonl" ] || { last=$(tail -c 1 -- "$OPT/deploys.jsonl" 2>/dev/null | od -An -tu1) && [ "${last// /}" = 10 ]; }; then # that
    end='' # fails ends a line too, a blank one at worst, which the readers skip (#1460's Codex,
  fi # rounds 1 and 3)
  # A wheel's is appended only whole, of the form its readers take, its time read: never an
  # empty one, whatever failed in record_line (#1514's Codex, round 2). Said, since what failed
  # there may have printed nothing: `place_wheel`'s line names a failure above it (#1462 item 35)
  [ $# = 0 ] || [[ $RECORD == '{"ts":"'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]'Z","event":"wheel",'*"$2}" && $RECORD != *$'\n'* ]] || { note "The record of $V's fleet wheel could not be made whole, so none was added."; return 1; }
  printf '%s%s\n' "$end" "$RECORD" >>"$OPT/deploys.jsonl" || { [ $# != 0 ] || record_notes; return 1; }
  chmod 0644 "$OPT/deploys.jsonl" && return # its mode alone, after an append that went (round 3)
  [ $# != 0 ] || note "$RECORD_OF and recorded, but $OPT/deploys.jsonl's mode can't be set: fix the cause, then run on the server:"
  [ $# != 0 ] || note "  sudo chmod 0644 $OPT/deploys.jsonl"
  return 1
}
# record_notes: its recovery, for a deploy that a rerun refuses, $V being current (#1380's Codex;
# #1422 item 1d), never a wheel's (`record`): the append again, as `record` makes it, under the
# deploy lock (item 1c, by 7567389182). Nothing is truncated: a cut append's bytes stay one line
# of their own
record_notes() {
  if grep -qxF -- "$RECORD" "$OPT/deploys.jsonl" 2>/dev/null; then # added, its mode cut (round 4)
    note "$RECORD_OF and recorded, but $OPT/deploys.jsonl's mode may not be set: run on the server:"
    note "  sudo chmod 0644 $OPT/deploys.jsonl"
    return
  fi
  note "$RECORD_OF, but its record is not in $OPT/deploys.jsonl: once the cause above is fixed, add it on the server:"
  note "  sudo flock $PREFIX/run/zab-admin-deploy.lock bash -c 'f=$OPT/deploys.jsonl; e=\"\\\\n\"; if [ ! -s \"\$f\" ] || { l=\$(tail -c 1 \"\$f\" | od -An -tu1) && [ \"\${l// /}\" = 10 ]; }; then e=; fi; printf \"\$e%s\\\\n\" \"\$1\" >>\"\$f\" && chmod 0644 \"\$f\"' bash '$RECORD'"
}

server_main() {
  local commit='' manifest='' base=- diff=- bootstrap=0 downgrade=0 wheel='' wheel_sha='' running=''
  local build_wheel=0 plan_wait='' interrupt='' cut=''
  local kind f
  V='' PAYLOAD='' BUILDING='' WORK='' CONSOLE_HOST='' REL='' IN_BAND='' WHEEL_BUILD='' FILES_TREE='' HELD='' KEPT='' HELD_BY='' PHASE='' RECORD='' RECORD_OF='' BOOTING='' LEFT=()
  while [ $# -gt 0 ]; do
    case $1 in
      --bootstrap) bootstrap=1 BOOTING=1 && shift && continue ;;
      --downgrade) downgrade=1 && shift && continue ;;
      --build-wheel) build_wheel=1 && shift && continue ;; # !upgrade-server's (#569)
    esac
    [ $# -ge 2 ] || die "$1 needs a value"
    case $1 in
      --server) PAYLOAD=$2 ;;
      --version) V=$2 ;;
      --commit) commit=$2 ;;
      --manifest) manifest=$2 ;;
      --base) base=$2 ;;
      --diff-sha256) diff=$2 ;;
      --wheel) wheel=$2 ;;
      --wheel-sha256) wheel_sha=$2 ;;
      --in-band) IN_BAND=$2 ;; # !upgrade-server's plan, from its apply helper (#569)
      --plan-wait) plan_wait=$2 ;; # minutes (#989)
      *) die "unknown option $1" ;;
    esac
    shift 2
  done
  [[ $V =~ $VERSION_RE && $commit =~ $HEX_RE && $manifest =~ $SHA_RE ]] || die "bad arguments"
  [[ ($base == - || $base =~ $VERSION_RE) && ($diff == - || $diff =~ $SHA_RE) ]] || die "bad arguments"
  [[ -z $IN_BAND || $IN_BAND =~ ^P-[1-9][0-9]{0,8}$ ]] || die "bad arguments"
  [[ -z $IN_BAND || ($bootstrap == 0 && -z $wheel) ]] || die "--in-band is an upgrade's alone"
  [[ $build_wheel == 0 || ($bootstrap$downgrade == 00 && -z $wheel$IN_BAND && $base$diff == --) ]] ||
    die "--build-wheel goes alone"
  [[ -z $plan_wait || ($plan_wait =~ $WAIT_RE && $bootstrap$build_wheel == 00 && -z $IN_BAND$wheel) ]] ||
    die "bad arguments"
  [[ -d $PAYLOAD && -f $PAYLOAD/release.bundle ]] || die "no payload"
  PAYLOAD=$(cd "$PAYLOAD" && pwd) # absolute: the server half works from "/"
  PREFIX=${ZAB_DEPLOY_PREFIX:-}
  [[ -z $PREFIX || $PREFIX == /* ]] || die "ZAB_DEPLOY_PREFIX must be absolute"
  OPT=$PREFIX/opt/zab-admin ETC=$PREFIX/etc/zab-admin VAR=$PREFIX/var/lib/zab-admin
  BUILT=$OPT/built # each finished release's marker (`build`, #1464)
  SYSTEMD=$PREFIX/etc/systemd/system CADDY=$PREFIX/etc/caddy
  UV=$OPT/uv/uv PYTHON=/usr/bin/python3
  PASS=()
  if [ -n "$PREFIX" ]; then
    [ "$(id -u)" != 0 ] || die "ZAB_DEPLOY_PREFIX is for the unprivileged tests"
    UV=$(command -v uv) PYTHON=${ZAB_DEPLOY_PYTHON:-$(command -v python3)}
    for f in UV_DEFAULT_INDEX UV_OFFLINE; do [ -z "${!f:-}" ] || PASS+=("$f=${!f}"); done
  else
    [ "$(id -u)" = 0 ] || die "the server half runs as root"
  fi
  # The self-check below guards against running the wrong copy of deploy.sh, not against a
  # compromised deployer account: bash is already reading this user-writable file.
  SELF=$(cd "$(dirname "$0")" && pwd -P)/${0##*/}
  cd /
  exec </dev/null # nothing here reads the terminal, so no child gets it
  shopt -s nullglob
  mkdir -p "$PREFIX/run"
  exec 9>"$PREFIX/run/zab-admin-deploy.lock"
  flock -n 9 || die "another deploy is running"
  # server_cleanup alone, and its first line the `|| :` list (as laptop_cleanup's, above): a
  # signal that reaches bash between a child's fork and its wait runs the trap once the child
  # has ended, its first command taking the child's status, and under `set -e` a command put
  # before either would end the trap there, the whole clean-up lost (#1374; #1467's review,
  # N1). test_deploy_sh_traps holds both.
  trap server_cleanup EXIT
  WORK=$(mktemp -d)
  mkdir "$WORK/home"
  export HOME=$WORK/home XDG_CONFIG_HOME=$WORK/home # no root dotfile reaches git or anything else
  take_payload
  if [ -e "$PAYLOAD/interrupt-plans" ]; then # --interrupt-plans' reason (#989), never in a command line
    interrupt=$(<"$PAYLOAD/interrupt-plans")
    [[ $interrupt =~ $REASON_RE && $bootstrap$build_wheel == 00 && -z $IN_BAND$wheel ]] || die "bad arguments"
  fi
  if [ "$bootstrap" = 1 ]; then
    if [ -e "$OPT/current" ] || [ -L "$OPT/current" ]; then die "already bootstrapped"; fi
    priv env DEBIAN_FRONTEND=noninteractive apt-get -q update
    priv env DEBIAN_FRONTEND=noninteractive apt-get -q -y install "${PACKAGES[@]}"
    install_etc
  fi
  REPO=$WORK/repo
  GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git init -q --bare --template= "$REPO"
  mkdir -p "$REPO/info"
  # Above every .gitattributes of the tree: `git archive` then writes each blob as committed.
  echo '* -export-subst -export-ignore -ident -text -eol -filter -working-tree-encoding' >"$REPO/info/attributes"
  g -c maintenance.auto=false fetch -q "$PAYLOAD/release.bundle" "refs/tags/$V:refs/tags/$V"
  # fetch.fsckObjects doesn't apply to a bundle (git 2.43): check every object it brought.
  g -c fsck.hasDotdot=error fsck --strict --no-dangling --no-progress >/dev/null 2>&1 ||
    die "$V: the bundle holds malformed objects"
  kind=$(release_kind "$ETC/admin.toml")
  verify_tag "$V" "$ETC/allowed_signers" "$kind"
  [ "$COMMIT" = "$commit" ] || die "$V is $COMMIT here, $commit on the laptop"
  release_paths "$COMMIT"
  MANIFEST=$(tree_of | sha256)
  [ "$MANIFEST" = "$manifest" ] || die "$V: the release tree differs from the laptop's"
  FILES_TREE=$(files_tree) # the files host's code (#993), for the record: before anything is installed
  g show "$COMMIT:workshop/adminserver/deploy.sh" | cmp -s - "$SELF" || die "this deploy.sh is not $V's"
  if [ -n "$wheel" ]; then
    [[ $wheel == "zulip_agent_bridge-${V#v}-py3-none-any.whl" && $wheel_sha =~ $SHA_RE ]] || die "bad wheel"
    [ "$(sha256 <"$PAYLOAD/$wheel")" = "$wheel_sha" ] || die "$wheel: wrong SHA-256"
    place_wheel "$wheel" "$PAYLOAD/$wheel" "$wheel_sha"
    return
  fi
  if [ "$build_wheel" = 1 ]; then # !upgrade-server's (#569): the wheel built here, if none is there
    wheel=zulip_agent_bridge-${V#v}-py3-none-any.whl
    if wheel_there "$wheel"; then # its SHA-256 read apart: a failed read stops here, where in the note it would print another (#1462 item 37)
      wheel_sha=$(as_user zab-admin cat -- "$VAR/releases/wheels/$wheel" | sha256) ||
        die "$wheel is there, but its SHA-256 could not be read, so nothing was built or changed"
      note "$wheel is already there, not built again: SHA-256 $wheel_sha."
      return
    fi
    [ -n "$PREFIX" ] || install_uv
    imds_active # zab-build runs the backend, and the rule keeps it off the role (#901, Codex)
    server_wheel "$wheel"
    place_wheel "$wheel" "$WORK/$wheel" "$(sha256 <"$WORK/$wheel")"
    return
  fi
  [ -n "$PREFIX" ] || install_uv
  if [ -L "$OPT/current" ]; then
    running=$(readlink "$OPT/current")
    running=${running##*/}
    [[ $running =~ $VERSION_RE ]] || die "current is $running, not a release"
    [ "$bootstrap" = 0 ] || die "already bootstrapped"
    [ "$V" != "$running" ] || die "$V is running"
    ! older "$V" "$running" || [ "$downgrade" = 1 ] || die "$V is older than $running: --downgrade"
  else
    [ "$bootstrap" = 1 ] || die "no release is running: --bootstrap"
    # Users, directories and the IMDS rule first, which the build and every unit rely on: from
    # the commit's blobs, checked before root installs or starts any of it.
    mkdir "$WORK/base"
    g archive --format=tar "$COMMIT" -- workshop/adminserver | tar -xf - -C "$WORK/base" --no-same-owner
    check_tree unpacked "$WORK/base" workshop/adminserver
    install_files "$WORK/base/workshop/adminserver"
    install_units "$WORK/base/workshop/adminserver" # the IMDS rule's, before the build
    priv systemctl enable --now zab-admin-imds.service
  fi
  imds_active
  REL=$OPT/releases/$V
  build "$REL"
  # The plans in flight, which the bots' restart below would interrupt (ADMIN §2.4 step 6, #989),
  # from this release's zab.admin.inflight as zab-admin, which reads state.db read-only and takes
  # the bot's lock only as a probe, shared, for an instant: it waits for a plan applying or
  # approved, then refuses (a Ctrl-C takes effect only when the wait ends, and stops it). Before
  # anything is installed, so that a refusal leaves the server as it was, but for REL, finished
  # and marked, which the deploy again uses as it is (#1464). In-band, the bot holds
  # every workshop's lock for the upgrade's own plan, which applies now; a bootstrap has no bot.
  # --hold (#1298): a running bot that has it holds every approval from then to the restart
  if [ "$bootstrap" = 0 ] && [ -z "$IN_BAND" ]; then
    HELD=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n') # the hold's ID, for server_cleanup (#1337)
    HELD_BY=$(($(date +%s) + ${plan_wait:-15} * 60 + 600)) # its until, at the earliest, for kept_note's line: from before the check, the wait and inflight.GRACE (#1356)
    local -a how=(--hold --id "$HELD" --wait "$((${plan_wait:-15} * 60))")
    [ -z "$interrupt" ] || { how=(--report) && HELD=-; } # no hold: its bot's restart still checked last (#1422, N4)
    local status=0
    if cut=$(inflight "${how[@]}") || { status=$? && false; }; then
      [[ $cut =~ $CUT_RE ]] || die "the plans check printed something other than plan IDs"
    elif [ -n "$interrupt" ]; then
      cut=unknown
      note "The plans check failed (above): going on, as --interrupt-plans says."
    elif [ "$status" = 3 ]; then # the hold, not the plans (#1337)
      die "the bots' hold for the restart was refused, or ended before it (above): nothing was deployed. Deploy again as that line says"
    else
      die "a plan is applying or approved, or state.db can't be read (above): nothing was deployed. Deploy again once its result is posted, or, for a plan that is stuck, with --interrupt-plans REASON, which the deploy record keeps"
    fi
  fi
  # Every step before `current` moves: a failure leaves `current` as it was (none, for a
  # bootstrap), and the running release's units as they were, so the same command can run again.
  # REL stays, finished and marked, and that command uses it as it is: no failure removes a
  # release a cut run's child may still run from (#1464). Each step is idempotent. The new
  # release's units are installed and loaded only after the switch, just before the restart (#348).
  install_system
  if [ "$bootstrap" = 1 ]; then
    install_secrets
    fleet_key
  fi
  # The record goes with the switch, before the restart: it always names the release `current`
  # points to. A unit that then fails to start is an operational fault, retried by hand (#338).
  record_line "$([ "$bootstrap" = 1 ] && echo bootstrap || echo upgrade)" \
    ",\"from\":\"${running:--}\",\"base\":\"$base\",\"diff_sha256\":\"$diff\",\"downgrade\":$([ "$downgrade" = 1 ] && echo true || echo false)${IN_BAND:+,\"plan\":\"$IN_BAND\"}${interrupt:+,\"interrupt_plans\":\"$interrupt\",\"interrupted\":\"$cut\"}"
  switch "$REL" # its rename PHASE=switch: from there, REL and the hold stay (#1422, N1)
  PHASE=record # what is left after the switch, for the clean-up (#1380's Codex, round 3)
  KEPT=$HELD HELD= # from here, any way out keeps the hold, to its time, for the restart (#1356)
  note "$OPT/current is $V."
  record || units_failed "$REL/workshop/adminserver" # its record failed: the units' too (#1380's Codex)
  PHASE=units
  install_units "$REL/workshop/adminserver" || units_failed "$REL/workshop/adminserver"
  restart # its PHASE, set with LEFT (#1380's review, N2)
}

((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 404)) || die "bash 4.4 or newer, please (macOS: brew install bash)"
if [ "${1:-}" = --server ]; then server_main "$@"; else laptop_main "$@"; fi
