r"""A28's test files host (#993's design §7; docs/ADMIN.md §7): a `zab-role=test` instance
provisioned beside the rig's admin server, and bootstrapped with the README's own block
(`bootstrap_block`). The harness reaches it as it reaches the server: SSH as `ubuntu` with
sudo, pinned, forwarding nothing (`harness/vm.Vm`), argument lists only.

What A28 needs from the environment, all four or the scenario skips (`settings` checks each):

- `ZAB_ADMIN_E2E_FILES_HOST`: the host's name, exactly its address dashed, then `.sslip.io`
  (`203-0-113-5.sslip.io`), so that Caddy gets a certificate and the helper's `https://{host}`
  selftest works as on production (#1124's re-review, N1), and so that the name the bot reaches
  is the address the harness acts on as root (#1128's review, B2);
- `ZAB_ADMIN_E2E_FILES_IP`: that address, an IPv4 one, for SSH;
- `ZAB_ADMIN_E2E_FILES_KNOWN_HOSTS`: its pinned host key's file;
- `ZAB_ADMIN_E2E_FILES_REQUEST_URL`: what its `update.toml` reads requests from, the rig's
  admin server's `/_zab/files-host/request.json`, by the block's own pattern. The rig's console
  is `https://admin-e2e.localhost` (Caddy's own CA), which the host can't verify, and the
  helper follows no redirect, so this is plain `http://<the rig server's address>/…`: the
  host's `allow_http_request`, an rc host's alone.

**The rig server's plain-http site** (#1128's Codex review, round 3; review 3, B1): A28 adds
`RIG_HTTP_SITE` to the server's Caddyfile itself, for its run alone (`INSTALL_HTTP_SITE`: the
file saved, the new one validated, renamed into place, Caddy restarted), checks from the test
host that the URL answers 404 (`REQUEST_PROBE`), and puts the saved file back in its `finally`
(`RESTORE_CADDYFILE`). It can't be added at provisioning: every deploy rewrites the Caddyfile,
A10b's included. Nothing else of the server is reachable that way.

**A provisioning prerequisite:** the rig server's security group admits TCP 80 from the test
files host's address. The rig's own `ensure_group` manages port 22's rules alone, so it never
removes that rule. Without it, the probe reads nothing and A28 skips, saying so.

The test host differs from production in its values alone: `RELEASE_KIND=rc`, the rig's public
release repository (`upgrade.PUBLIC_ENV`), the rig's test signer in `ALLOWED`, and that
signer's fingerprint in place of SECURITY.md's in the block's one check of it. Its dedicated key
is the rig's SSH key (`ZAB_ADMIN_E2E_SSH_KEY`): the block leaves that key alone in
`authorized_keys`, and A28's own SSH logs in with it.

**The bootstrap, once per test host** (#1128), from the repository's root. The
`cd` is in a subshell, so the lines can be pasted again from the same place:

    T=$(mktemp -d)
    (cd tests && uv run python -m e2e.admin.harness.files_host \
      --scratch <a zab-test* repository> --release <an rc>) >"$T/block.sh"
    ssh -o IdentitiesOnly=yes -o ForwardAgent=no -i "$ZAB_ADMIN_E2E_SSH_KEY" \
      -o UserKnownHostsFile="$ZAB_ADMIN_E2E_FILES_KNOWN_HOSTS" \
      ubuntu@"$ZAB_ADMIN_E2E_FILES_IP" bash -s <"$T/block.sh"
    # ok: … (nine lines; or eight, with `warning: <REQUEST_URL> answers …` before the last,
    # when the rig server doesn't answer it, as outside A28's run it may not: the warning
    # is expected then), then the selftest's deploy key, for the scratch repository's
    # deploy keys, with write access

The first command builds the block from the environment above and the rig: its SSH key's
fingerprint as `DEDICATED_FP`, its `signing` key as `ALLOWED`, and
`ZAB_ADMIN_E2E_PUBLIC_RELEASE_REPO`, by its HTTPS address, as `PUBLIC_REPO`. The second runs it
in a fresh login with the rig's key, which step 2 checks.

**A test host without the helper** (#1139; one installed as v0.2.19's README installs one) gets
`--release` first, by that release's own helper: an rc with `first.py`, tagged in the public
release repository and signed by the rig's `signing` key, as A10b's good rc is, and one whose
install runs in a unit of its own: `python3 workshop/adminserver/files-host/first.py --unit`,
in its checkout, prints `zab-files-first-install`. An rc from before #1148 (v0.2.24rc22, for
one) has no `--unit`, and the block refuses it, with nothing changed. The block is
built once, and the ssh command run twice. Its first run ends `stopped: that key can't push to
<scratch> yet`, with the selftest's deploy key, which goes among the scratch repository's
deploy keys, with write access. Then the ssh command alone, again, with the block already
built (`$T/block.sh`): it installs the rc (about 7 minutes), then prints the lines above,
twelve `ok:` in all, the last one that the key pushes to the repository already (and a
thirteenth, `ok: python3-venv, …`, only from a run that installed it as well, which on a host
without it is the first, ending with the key, unless the key could push already). A host that
has the helper takes `--release` for its form alone.

**A28 after it** needs the host on another `files_tree` than the server's release: it skips
otherwise, before it tests anything. No rc that A10 or A10b builds of the same commit gives
one. Such a release changes the version's two files (`pyproject.toml`, `src/zab/__init__.py`:
`harness/release.py`), and A10b's good rc adds a review file under `workshop/adminserver/`
and a `CHANGELOG.md` (`upgrade.hidden_files`): none of them is in a `files_tree`
(`workshop/adminserver/files-host-paths`). So the rcs those two scenarios build of one commit
have the same tree, A10b's `running` and `good` among them. What works: bootstrap the host
with one run's good rc (one with `--unit`, above), then run `A10,A10b,A28` at a later commit
whose files-host paths differ. A28 then updates the host in-band, from the rc it was
bootstrapped with to that run's.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENVS = ("ZAB_ADMIN_E2E_FILES_HOST", "ZAB_ADMIN_E2E_FILES_IP", "ZAB_ADMIN_E2E_FILES_KNOWN_HOSTS",
        "ZAB_ADMIN_E2E_FILES_REQUEST_URL")  # fmt: skip


def named() -> bool:
    """Whether this run names a test files host, which is then the admin side's (`limit`)."""
    return bool(os.environ.get(ENVS[0], "").strip())


README = Path(__file__).resolve().parents[4] / "workshop" / "files" / "README.md"
#: SECURITY.md's maintainer key's fingerprint, as the block checks it.
MAINTAINER_FP = "SHA256:gTGOWot/5rxMwPKceRsy7CGeDWQMLK/LvuDeq0xzQds"
#: The block's own patterns of its values (README, step 1), applied before they are set: an
#: unquoted assignment runs whatever follows a space (#1128's review, B1).
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
VALUE_PATTERNS = {
    "FILES_HOST": re.compile(rf"{_LABEL}(?:\.{_LABEL}){{0,20}}", re.ASCII),
    "SCRATCH": re.compile(r"(?!\.\.?$)[A-Za-z0-9_.-]{1,100}", re.ASCII),
    "REQUEST_URL": re.compile(
        r"https?://[A-Za-z0-9.-]{1,253}(?::[0-9]{1,5})?/[A-Za-z0-9._~/-]{0,200}", re.ASCII
    ),
    "DEDICATED_FP": re.compile(r"SHA256:[A-Za-z0-9+/]{43}", re.ASCII),
    "RELEASE_KIND": re.compile(r"final|rc", re.ASCII),
    "RELEASE": re.compile(r"v[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:rc[0-9]{1,6})?", re.ASCII),
    "PUBLIC_REPO": re.compile(
        r"https://github\.com/[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}\.git", re.ASCII
    ),
}
_ALLOWED = re.compile(r'[A-Za-z0-9@._+-]{1,100} namespaces="git" ssh-ed25519 [A-Za-z0-9+/=]{1,200}',
                      re.ASCII)  # fmt: skip
_FINGERPRINT = VALUE_PATTERNS["DEDICATED_FP"]
_PATH = re.compile(r"/[A-Za-z0-9._@+/-]{1,4095}", re.ASCII)
STATE = "/var/lib/zab-files-update"
STATUS = f"{STATE}/status/status.json"
#: Kills the helper's run once its switch marker appears. The marker is written just before
#: the first rename (switch.py, `switch`), and the two renames take microseconds while this
#: polls every 50 ms, so in practice the kill lands after both, during the restart or the
#: checks: recovery's both-renames path, the release rolled back (#1128's review, N2). A kill
#: between the renames is covered offline only (test_adminserver_files_switch.py).
#: $1: seconds, within the step's own wait (chat.APPLY_S); $2: its stop file, which ends it at
#: once, unarmed (STOP_KILLER: #1128's Codex review 7088305135, so that a failed step 3 leaves
#: nothing armed on the host), as does STOP_ALL (STOP_EARLIER, at each A28's start: one cut
#: before its `finally` is stopped by the next); $3: the marker.
KILL_AT_THE_SWITCH = r"""set -eu
[[ $2 =~ ^/run/zab-a28-stop-[0-9a-f-]{1,64}$ ]] || exit 2
end=$(( $(date +%s) + $1 ))
stop=$2
touch -- "$stop.armed"
trap 'rm -f -- "$stop.armed"' EXIT
stopped() { [ -e "$stop" ] || [ -e /run/zab-a28-stop-all ]; }
until [ -e "$3" ]; do
  ! stopped || { echo "stopped"; exit 4; }
  [ "$(date +%s)" -lt "$end" ] || { echo "no switch within $1 s"; exit 3; }
  sleep 0.05
done
! stopped || { echo "stopped"; exit 4; }
systemctl kill -s KILL zab-files-update.service
echo killed
"""
#: Every killer an earlier A28 left armed stopped: each says it is armed by its `.armed` file,
#: which it removes as it ends; this waits until none is left (5 s at most: a killer killed
#: itself leaves its file), then the common stop file goes (#1128's review 4).
STOP_EARLIER = r"""set -eu
touch /run/zab-a28-stop-all
for _ in $(seq 100); do
  compgen -G '/run/zab-a28-stop-*.armed' >/dev/null || break
  sleep 0.05
done
rm -f /run/zab-a28-stop-all
"""
MARKER = f"{STATE}/switch-pending"
#: The killer's stop file ($1: /run/zab-a28-stop- and hex or dashes alone), made, or removed
#: once the killer has ended.
STOP_KILLER = r"""set -eu
[[ $1 =~ ^/run/zab-a28-stop-[0-9a-f-]{1,64}$ ]] || exit 2
touch -- "$1"
"""
CLEAN_KILLER = r"""set -eu
[[ $1 =~ ^/run/zab-a28-stop-[0-9a-f-]{1,64}$ ]] || exit 2
rm -f -- "$1"
"""
#: The rig server's plain-http site for A28 (module doc), its address in place of ADDRESS: the
#: request's one file, as the server's own Caddyfile serves it, and nothing else.
RIG_HTTP_SITE = """# zab A28: begin (tests/e2e/admin/harness/files_host.py), for one run
http://ADDRESS {
	handle /_zab/files-host/request.json {
		root * /var/lib/zab-files-request
		rewrite * /request.json
		header Cache-Control "no-store"
		file_server
	}
	handle {
		respond 404
	}
}
# zab A28: end
"""
#: How the scripts below find the release's own Caddyfile in the current one: the current one
#: with A28's block, from its begin line to its end line, taken out (#1128's review 4, B1').
#: The current file is the truth: a deploy since an earlier, cut run rewrote it (with no
#: block), so a copy saved then is older than the release's, and is never put in place.
_RELEASE_FILE = r"""
cf=/etc/caddy/Caddyfile
begin='# zab A28: begin (tests/e2e/admin/harness/files_host.py), for one run'
release_file() {  # the current Caddyfile without A28's block, on standard output
  awk -v b="$begin" -v e='# zab A28: end' \
    '$0 == b {skip = 1} !skip {print} $0 == e {skip = 0}' "$cf"
}
"""
#: The rig server's Caddyfile with RIG_HTTP_SITE (standard input) added, for A28's run alone.
#: Its base is the release's file: the current one, or, when an earlier run was cut after it
#: installed its block, the current one without it (never a copy saved before a deploy). The
#: base is saved afresh as Caddyfile.a28, a check for RESTORE_CADDYFILE; the new file is
#: validated before a rename puts it in place, then Caddy restarted.
INSTALL_HTTP_SITE = (
    r"""set -eu
"""
    + _RELEASE_FILE
    + r"""
base=$(mktemp "$cf.a28base.XXXXXX")
new=$(mktemp "$cf.a28new.XXXXXX")
trap 'rm -f -- "$base" "$new"' EXIT
release_file >"$base"
[ -z "$(tail -c 1 -- "$base")" ] || echo >>"$base"  # its last line ended: the block's begins
cat -- "$base" - >"$new"
chmod 0644 -- "$base" "$new"
caddy validate --adapter caddyfile --config "$new" >/dev/null 2>&1 || {
  echo "the Caddyfile with A28's site doesn't validate: nothing changed"; exit 3; }
mv -f -- "$base" "$cf.a28"
mv -f -- "$new" "$cf"
systemctl restart caddy
echo installed
"""
)
#: The release's Caddyfile back: the current one without A28's block, which must be the copy
#: INSTALL_HTTP_SITE saved (or it refuses, loudly, changing nothing), validated, by a rename,
#: then Caddy restarted. A current file with no block (a deploy rewrote it since, or nothing
#: was installed) is the release's already: nothing is moved, and a stale copy goes.
RESTORE_CADDYFILE = (
    r"""set -eu
"""
    + _RELEASE_FILE
    + r"""
if ! grep -qxF -- "$begin" "$cf"; then
  rm -f -- "$cf.a28"
  echo "nothing to restore: $cf has no A28 site"; exit 0
fi
new=$(mktemp "$cf.a28new.XXXXXX")
trap 'rm -f -- "$new"' EXIT
release_file >"$new"
chmod 0644 -- "$new"
if [ -e "$cf.a28" ] && ! cmp -s -- "$new" "$cf.a28"; then
  echo "refused: $cf without A28's site is not the copy A28 saved ($cf.a28): look at both"
  exit 3
fi
caddy validate --adapter caddyfile --config "$new" >/dev/null 2>&1 || {
  echo "refused: $cf without A28's site doesn't validate: nothing changed"; exit 3; }
mv -f -- "$new" "$cf"
rm -f -- "$cf.a28"
systemctl restart caddy
echo restored
"""
)
#: Whether a request is served on the rig server: one left would be read by the test host.
REQUEST_SERVED = "/var/lib/zab-files-request/request.json"
#: What the test host reads at the request's URL ($1), as its helper would: no redirect.
REQUEST_PROBE = r"""set -u
curl -s -o /dev/null -w '%{http_code}' --max-time 20 --proto '=http,https' -- "$1" || true
"""
#: allowed_signers set aside for another key's line ($1, on standard input), or put back.
SIGNERS_ASIDE = r"""set -eu
f=/etc/zab-files/allowed_signers
[ -e "$f.a28" ] || cp -p -- "$f" "$f.a28"
install -m 0644 -o root -g root /dev/stdin "$f.new"
mv -f -- "$f.new" "$f"
"""
SIGNERS_BACK = r"""set -eu
f=/etc/zab-files/allowed_signers
[ ! -e "$f.a28" ] || mv -f -- "$f.a28" "$f"
"""


@dataclass(frozen=True, slots=True)
class Settings:
    name: str
    ip: str
    known_hosts: Path
    request_url: str

    @property
    def url(self) -> str:
        return f"https://{self.name}"


def settings(env: Mapping[str, str] | None = None) -> Settings | None:
    """The test files host from the environment (module doc), or None when it names none.
    Raises ValueError for a name that isn't an sslip.io one."""
    env = os.environ if env is None else env
    values = [env.get(name, "") for name in ENVS]
    if not all(values):
        return None
    name, ip, known_hosts, request_url = values
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        raise ValueError(f"{ENVS[1]}: expected an IPv4 address") from None
    if name != f"{str(address).replace('.', '-')}.sslip.io":
        raise ValueError(f"{ENVS[0]}: expected {ENVS[1]}'s address, dashed, then .sslip.io")
    if not _PATH.fullmatch(known_hosts):
        raise ValueError(f"{ENVS[2]}: expected an absolute path, no quotes or spaces")
    if not VALUE_PATTERNS["REQUEST_URL"].fullmatch(request_url):
        raise ValueError(f"{ENVS[3]}: expected the block's REQUEST_URL pattern")
    return Settings(name, str(address), Path(known_hosts), request_url)


def block() -> str:
    """The README's bootstrap block, as the offline test takes it (test_bootstrap.py)."""
    text = README.read_text(encoding="utf-8")
    start = text.index("## The in-band update's bootstrap (once)")
    found = re.search(r"```bash\n(FILES_HOST=.*?)```", text[start:], re.S)
    assert found, "the README has no bootstrap block"
    return found[1]


def bootstrap_block(values: Mapping[str, str], allowed: str, fingerprint: str) -> str:
    """The README's block for the test host: each of `values` (FILES_HOST, SCRATCH, REQUEST_URL,
    DEDICATED_FP, RELEASE_KIND, RELEASE, PUBLIC_REPO) and ALLOWED set, and the one check of
    SECURITY.md's fingerprint made against `fingerprint`, the test signer's. Nothing else of it
    changes."""
    script = block()
    if set(values) != set(VALUE_PATTERNS):
        raise ValueError(f"expected exactly {sorted(VALUE_PATTERNS)}")
    for name, value in values.items():  # no space, quote or `$`: each pattern's (B1)
        if not VALUE_PATTERNS[name].fullmatch(value):
            raise ValueError(f"{name}: not a value of the block's pattern")
    if not _ALLOWED.fullmatch(allowed):
        raise ValueError("ALLOWED: not an allowed_signers line of an ed25519 key")
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise ValueError("the signer's fingerprint: expected SHA256: and 43 characters")
    for name, value in {**values, "ALLOWED": allowed}.items():
        line = f"{name}='{value}'" if name == "ALLOWED" else f"{name}={value}"
        script, n = re.subn(rf"^{name}=.*$", lambda _, line=line: line, script, count=1,
                            flags=re.M)  # fmt: skip
        if n != 1:
            raise ValueError(f"the block has no line {name}=")
    if script.count(MAINTAINER_FP) != 1:
        raise ValueError("the block checks SECURITY.md's fingerprint other than once")
    return script.replace(MAINTAINER_FP, fingerprint)


def with_files_host(toml: str, url: str) -> str:
    """The rig's admin.toml with `files_host_url`, before its first table."""
    if re.search(r"(?m)^files_host_url = ", toml):
        return re.sub(r"(?m)^files_host_url = .*$", f"files_host_url = {json.dumps(url)}", toml)
    head, sep, rest = toml.partition("\n[")
    return f"{head}\nfiles_host_url = {json.dumps(url)}\n{sep.lstrip(chr(10))}{rest}"


def running_tree(status_text: str) -> str:
    """The files_tree the host's status says it runs, or ""."""
    try:
        found = json.loads(status_text)
    except ValueError:
        return ""
    running = found.get("running") if isinstance(found, dict) else None
    tree = running.get("files_tree") if isinstance(running, dict) else None
    return tree if isinstance(tree, str) else ""


def phase(status_text: str) -> tuple[str, str]:
    """(plan, phase) of the host's status, read on the host; ("", "") when there is none."""
    try:
        found = json.loads(status_text)
    except ValueError:
        return "", ""
    if not isinstance(found, dict):
        return "", ""
    return str(found.get("plan", "")), str(found.get("phase", ""))


#: The host's record of each run (switch.record): a refusal's reason is there, and in its
#: journal; the status, which the admin server reads, says `refused` alone.
RECORDS = f"{STATE}/deploys.jsonl"
SIGNERS = "/etc/zab-files/allowed_signers"
_RELEASE = VALUE_PATTERNS["RELEASE"]


def plan_record(records_text: str, plan: str) -> dict:
    """The host's last record (`RECORDS`) of `plan`, or {} when it has none."""
    found: dict = {}
    for line in records_text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("plan") == plan:
            found = record
    return found


def signature_refused(record: Mapping, release: str, signers: str = SIGNERS) -> bool:
    """Whether `record` is the helper's refusal of `release`'s tag for its signer, in
    `tagcheck.verify`'s words for a key `signers` doesn't list: never a refusal before that
    check, as a fetch that failed (`the fetch of … failed`), which ends `refused` too (#1132)."""
    message = record.get("message")
    return (
        record.get("phase") == "refused"
        and isinstance(message, str)
        and message.startswith(f"{release}: not signed by a key in {signers}: ")
    )


def public_tag_commit(url: str, release: str, run: Callable[..., Any] | None = None) -> str:
    """The commit the tag `release` names in the repository at `url`, read with no credential,
    as the files host fetches it (`update.fetch`): its peeled commit, or "" when it has no such
    tag. RuntimeError when the repository can't be read.

    No credential of this machine's can reach the read (#1134's review, N2; Codex round 1): no
    credential helper, askpass program or prompt; no git configuration but its defaults (no
    `http.extraHeader`, no `insteadOf`): none global or system, none of a repository (it runs
    in an empty directory, the HOME it is given, with no repository above it), none from the
    environment (`GIT_CONFIG_COUNT`, `GIT_CONFIG_PARAMETERS`, `GIT_DIR`: its environment is
    PATH and the locale's alone, and those set here); and no `~/.netrc` or XDG one."""
    from e2e.admin.harness.release import local

    if not _RELEASE.fullmatch(release):
        raise ValueError(f"{release!r}: not a release name")
    ref = f"refs/tags/{release}"
    with tempfile.TemporaryDirectory(prefix="zab-a28-ls-remote-") as home:
        argv = ["git", "-C", home, "-c", "credential.helper=", "-c", "core.askPass=",
                "ls-remote", "--", url, ref, f"{ref}^{{}}"]  # fmt: skip
        env = {name: value for name, value in os.environ.items()
               if name in ("PATH", "LANG", "LANGUAGE") or name.startswith("LC_")}  # fmt: skip
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=os.path.dirname(home),
                   HOME=home)  # fmt: skip
        done = (run or local)(argv, env=env, timeout=60)
    if not done.ok:
        raise RuntimeError(f"git ls-remote {url}: {done.stderr.strip()[-300:]}")
    refs = {}
    for line in done.stdout.splitlines():
        sha, _, name = line.partition("\t")
        refs[name] = sha
    return refs.get(f"{ref}^{{}}", refs.get(ref, ""))


def _fingerprint(public: str) -> str:
    done = subprocess.run(["ssh-keygen", "-lf", "-"], input=public, capture_output=True,  # noqa: S607
                          text=True, check=True)  # fmt: skip
    return done.stdout.split()[1]


def allowed_line(signing_pub: str) -> str:
    """The rig's `signing` key as ALLOWED: its `allowed_signers` line, from the key's type and
    data alone (the rig's key file carries a comment, `zab-admin-e2e-signing`)."""
    from e2e.admin.harness.admin_toml import allowed_signers

    return allowed_signers(" ".join(signing_pub.split()[:2])).strip()


def public_repo(env: Mapping[str, str] | None = None, *, optional: bool = False) -> str:
    """PUBLIC_REPO: the rig's public release repository (`upgrade.PUBLIC_ENV`, `OWNER/NAME`, as
    `upgrade.release_repo` checks it), by its HTTPS address. ValueError for a value it refuses,
    and when it has none, unless `optional` (A28's: "" then, a skip; #1134's review, N1)."""
    from e2e.admin.harness.upgrade import PUBLIC_ENV, https_url, release_repo

    repo = release_repo(env, name=PUBLIC_ENV)
    if not repo and optional:
        return ""
    if not repo:
        raise ValueError(f"{PUBLIC_ENV}: the rig's public release repository, OWNER/NAME")
    return https_url(repo)


def main(argv: list[str] | None = None) -> int:
    """The test host's bootstrap block, on standard output (module doc)."""
    from e2e.admin.harness import rig as rigs

    p = argparse.ArgumentParser(prog="python -m e2e.admin.harness.files_host")
    p.add_argument(
        "--scratch", required=True, help="the host's scratch repository, a zab-test* one"
    )
    p.add_argument(
        "--release", required=True,
        help="RELEASE: what a host without the update helper gets, an rc the rig published",
    )  # fmt: skip
    args = p.parse_args(argv)
    if not os.environ.get("ZAB_ADMIN_E2E_SSH_KEY"):  # the ssh command's -i must be this key
        print("files_host: set ZAB_ADMIN_E2E_SSH_KEY, the key the ssh command logs in with",
              file=sys.stderr)  # fmt: skip
        return 2
    found, rig = settings(), rigs.load()
    if found is None:
        print(f"files_host: set {', '.join(ENVS)}", file=sys.stderr)
        return 2
    if not args.scratch.startswith("zab-test"):
        print("files_host: --scratch: a zab-test* repository alone", file=sys.stderr)
        return 2
    key = subprocess.run(["ssh-keygen", "-y", "-f", str(rig.ssh_key)], capture_output=True,  # noqa: S603, S607
                         text=True, check=True).stdout  # fmt: skip
    signing = (rig.keys / "signing.pub").read_text()
    values = {"FILES_HOST": found.name, "SCRATCH": args.scratch,
              "REQUEST_URL": found.request_url, "DEDICATED_FP": _fingerprint(key),
              "RELEASE_KIND": "rc", "RELEASE": args.release,
              "PUBLIC_REPO": public_repo()}  # fmt: skip
    print(bootstrap_block(values, allowed_line(signing), _fingerprint(signing)), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
