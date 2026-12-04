"""The files host's one-time bootstrap (workshop/files/README.md, *The in-band update's bootstrap
(once)*; #993, slice 5), offline: the README's block itself, run with bash under a root that
stands for `/` (`ZAB_BOOTSTRAP_ROOT`, its one seam), with fakes for sudo, journalctl, systemctl,
getent, useradd, systemd-tmpfiles and caddy, and the real ssh-keygen, install, sed and cmp. Above
all, that it never takes the key that logged the session in out of authorized_keys. The real
grep, ssh-keygen, find and timeout run behind wrappers, which make one fail when a test says so
(`FAIL`'s words): after it has printed its answer, where a test is of a failure taken for one.

A host without the helper (#1139; `OldHost`, of v0.2.19's layout) gets the release first. The
block's own fetch and verification of its tag run for real, against a repository under that root
(`public.git`, the block's stand-in for GitHub there), its tags signed by a key made here, in
SECURITY.md's key's place. `first.py`, which root runs from the copy the block took, is
`FIRST_PY`: a stand-in, which first checks that the copy imports as root will run it. The install
itself has the helper's own tests (tests/workshop/test_adminserver_files_first.py). The floor
alone is asked of the real first.py, which the block runs as `ubuntu` (`--floor`)."""

import fcntl
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
README = (ROOT / "workshop/files/README.md").read_text()
SECURITY = (ROOT / "SECURITY.md").read_text()
HELPER = ROOT / "workshop/adminserver/files-host"
(BLOCK,) = [b for b in re.findall(r"^```bash\n(.*?)^```$", README, re.S | re.M)
            if "ZAB_BOOTSTRAP_ROOT" in b]  # fmt: skip

(MAINTAINER_FP,) = re.findall(r"SHA256:[A-Za-z0-9+/]{43}", BLOCK)  # SECURITY.md's key's
#: What the block takes of the release for its first install: its `git archive`'s paths.
TAKEN = re.search(r'archive --format=tar "\$COMMIT" -- ((?:[^|\n]|\\\n)+?) \|', BLOCK)[1]
TAKEN = TAKEN.replace("\\\n", " ").split()
MARK = "var/lib/zab-files-update/first-install"  # the block's, while a first install is under way
#: A release's .gitattributes that would leave GitHub's host keys out of an archive, and write
#: the commit's ID into SUBST, a file root runs (OldHost appends the placeholder to it).
GITATTRIBUTES = (
    "workshop/adminserver/github-known-hosts export-ignore\n"
    "workshop/adminserver/files-host/*.py export-subst\n"
)
SUBST = "workshop/adminserver/files-host/host.py"
KEYGEN = shutil.which("ssh-keygen") or "ssh-keygen"
pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="no ssh-keygen")
#: Another ed25519 key than SECURITY.md's: GitHub's host key (github-known-hosts).
OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"

#: first.py's stand-in, as root runs it: `-I -B -S <copy>/…/first.py RELEASE TAG`. The copy
#: must import as root will run it (the real first.py's `--help`, with the system python). Then
#: it ends as `FAIL` says, or switches: what ran to `.old`; the copy's helper, the Caddyfile and
#: the release's unit in place. `killed` dies there, after the switch. `otherwise`: that
#: release's version is in place otherwise than as first.py installs one, a refusal as any;
#: `down`: it is in place as installed, and its service doesn't pass its checks; `four`: an exit
#: the block has no branch for. `lost`: first.py starts its unit (#1148), whose state step 1 asks
#: (`first-install-unit`, which the fake systemctl reads), and then the session goes: the block's
#: shell and first.py end, and the unit, which holds none of their descriptors, goes on.
FIRST_PY = """#!/bin/bash
R=$ZAB_BOOTSTRAP_ROOT
echo "first.py $*" >> "$R/calls"
/usr/bin/python3 "$@" --help >/dev/null || { echo "the copy doesn't import" >&2; exit 9; }
said="zab-files-update: first install:"
case " $FAIL " in *" helper-lock "*)  # the helper's lock first, as first.py takes update.locked
  exec 8>>"$R/var/lib/zab-files-update/lock"
  held="another run of the helper holds its lock: nothing was done"
  /usr/bin/flock -n 8 || { echo "$said $held" >&2; exit 1; } ;;
esac
case " $FAIL " in
  *" nopush "*) echo "$said the selftest's key can't push to Example/zab-scratch yet" >&2; exit 3 ;;
  *" refused "*) echo "$said the selftest failed (exit 1)" >&2; exit 1 ;;
  *" otherwise "*) echo "$said $5 runs here, but not as its helper installs it" >&2; exit 1 ;;
  *" down "*) echo "$said $5 is installed here, but zab-files doesn't pass its checks" >&2
    exit 1 ;;
  *" four "*) echo "$said $5 runs here, installed by hand" >&2; exit 4 ;;
  *" lost "*)  # the launcher starts the unit, which systemd runs outside the session; then
    # the session goes: the block's shell takes its hangup, and the launcher ends with it. The
    # unit holds none of the block's descriptors (its lock's, 9, nor its output), and goes on:
    # once that shell is gone, it says whether its copy and the mark are there, and stays at
    # work until the test says `ended`
    block=$PPID
    echo activating > "$R/first-install-unit"
    ( exec 9>&- >/dev/null 2>&1 </dev/null
      for _ in $(/usr/bin/seq 100); do kill -0 "$block" || break; /usr/bin/sleep 0.05; done
      [ -f "$4" ] && [ -d "$R/var/lib/zab-files-update/first-install" ] &&
        echo "with its copy and the mark" > "$R/went-on"
      for _ in $(/usr/bin/seq 600); do [ ! -e "$R/ended" ] || break; /usr/bin/sleep 0.05; done
      echo inactive > "$R/first-install-unit"
      touch "$R/install-ended" ) &
    kill -HUP "$block"
    kill -HUP $$ ;;
esac
copy=${4%/workshop/adminserver/files-host/first.py}
[ ! -e "$R/opt/zab-files/workshop/adminserver" ] || { echo "$said $5 runs already" >&2; exit 0; }
mv "$R/opt/zab-files" "$R/opt/zab-files.old"
mkdir -p "$R/opt/zab-files/workshop/files"
cp -r "$copy/workshop/adminserver" "$R/opt/zab-files/workshop/"
cp -r "$copy/src" "$R/opt/zab-files/"  # with its version file, which the floor reads
cp "$R/opt/zab-files.old/workshop/files/Caddyfile" "$R/opt/zab-files/workshop/files/"
cp "$copy/workshop/adminserver/files-host/zab-files.service" "$R/etc/systemd/system/"
case " $FAIL " in *" killed "*) kill -KILL $$ ;; esac
echo "$said switched and checked" >&2
"""
FAKES = {
    # sudo: the command itself, without -u USER (one user here); root's python is FIRST_PY.
    # `deaf=WORD`: it fails where the block asks root a question whose words hold WORD
    "sudo": '#!/bin/bash\n[ "$1" != -u ] || shift 2\n'
    'for w in $FAIL; do case "$w:$1 $*" in deaf=*:sh\\ *"${w#deaf=}"*) exit 1 ;; esac; done\n'
    '[ "$1" != /usr/bin/python3 ] || { shift; exec first.py "$@"; }\nexec "$@"\n',
    "first.py": FIRST_PY,
    # A count that fails with a number printed, as GNU grep's of a file it can't read (`0`, and
    # exit 2): step 8's of authorized_keys' lines (`nocount`), step 2's of the dedicated key's
    # (`keep-count`), the tag's of its pyproject.toml's version line (`version-count`)
    "grep": """#!/bin/sh
case " $FAIL :$*" in
  *" nocount "*":-c . "*authorized_keys) echo 0; exit 2 ;;
  *" keep-count "*":-c ."|*" version-count "*":-cxF version = "*) echo 1; exit 2 ;;
esac
exec /usr/bin/grep "$@"
""",
    # ssh-keygen itself, which fails once it has printed the fingerprint when the test says so:
    # ALLOWED's (`allowed-fp`), authorized_keys' at the block's end (`last-fp`)
    "ssh-keygen": """#!/bin/sh
/usr/bin/ssh-keygen "$@"
status=$?
case " $FAIL :$*" in
  *" allowed-fp "*":-lf -"|*" last-fp "*":-lf "*authorized_keys) exit 1 ;;
esac
exit $status
""",
    # `novenv`: python3-venv isn't there (dpkg-query's 1) until apt-get installs it;
    # `venv-fails`: dpkg-query fails once it has printed the status of a package installed;
    # `held`: installed, and held (its whole Status `hold ok installed`)
    "dpkg-query": '#!/bin/sh\ncase " $FAIL " in *" novenv "*)\n'
    '  [ -e "$ZAB_BOOTSTRAP_ROOT/venv-installed" ] || exit 1 ;; esac\n'
    'selected=install; case " $FAIL " in *" held "*) selected=hold ;; esac\n'
    'case $* in *"db:Status-Status"*) printf installed ;;\n'
    '  *) printf "$selected ok installed" ;; esac\n'
    'case " $FAIL " in *" venv-fails "*) exit 1 ;; esac\n',
    # apt-get, as root: it installs python3-venv, or fails as apt does (`apt-fails`)
    "apt-get": '#!/bin/sh\necho "apt-get $*" >> "$ZAB_BOOTSTRAP_ROOT/calls"\n'
    'case " $FAIL " in *" apt-fails "*) echo "E: Could not get lock" >&2; exit 100 ;; esac\n'
    '[ "$1" = update ] || touch "$ZAB_BOOTSTRAP_ROOT/venv-installed"\n',
    # the scan of a copy, which fails before it has printed anything when the test says so: of
    # every copy (`find`), or of the one root runs alone (`find-root`)
    "find": '#!/bin/sh\ncase " $FAIL :$1" in\n'
    '  *" find "*|*" find-root "*/first-install/*) exit 1 ;;\nesac\nexec /usr/bin/find "$@"\n',
    # an extraction of a copy, which fails as on a full disk when the test says so
    "tar": '#!/bin/sh\ncase " $FAIL " in *" untar "*)\n'
    '  echo "tar: workshop: Cannot mkdir: No space left on device" >&2; exit 2 ;;\nesac\n'
    'exec /usr/bin/tar "$@"\n',
    # the deadline of the block's git, which must not hold the block's lock (9). The fetch
    # runs out of it when the test says so (`slow`), or hangs while the block's shell gets the
    # terminal's Ctrl-C (`interrupt`), which never reaches the real timeout's own process group.
    # verify-tag says one half of a good signature and not the other: its good line, then exit
    # 1 (`verify-fails`); exit 0, with no principal named (`verify-unnamed`)
    "timeout": """#!/bin/sh
[ ! -e /proc/$$/fd/9 ] || echo "timeout: fd 9 is open" >> "$ZAB_BOOTSTRAP_ROOT/calls"
case " $FAIL $* " in
  *" slow "*" fetch "*) exit 124 ;;
  *" verify-fails "*" verify-tag "*) /usr/bin/timeout "$@"; exit 1 ;;  # its good line, then
  *" verify-unnamed "*" verify-tag "*)  # ends well, with the words of a key no principal matched
    /usr/bin/timeout "$@" >/dev/null 2>&1
    printf '%s\\n' 'Good "git" signature with ED25519 key SHA256:x' 'No principal matched.'
    exit 0 ;;
  *" type-fails "*" cat-file -t "*) /usr/bin/timeout "$@"; exit 1 ;;  # `tag` printed, then
  *" list-fails "*" ls-tree "*) /usr/bin/timeout "$@"; exit 1 ;;  # first.py's name printed, then
  *" interrupt "*" fetch "*)
    exec /usr/bin/timeout 5 sh -c 'kill -INT "$1"; sleep 5' sh "$PPID" >/dev/null 2>&1 ;;
esac
exec /usr/bin/timeout "$@"
""",
    # sshd's lines: $FAKE_JOURNAL's, or this session's alone, with the key the test says; the
    # helper's, each run's under its invocation ID (systemctl, below): one run's, or all
    "journalctl": """#!/bin/sh
journal="$ZAB_BOOTSTRAP_ROOT/helper-journal"
for a; do case $a in
  --sync) exit 0 ;;
  _SYSTEMD_INVOCATION_ID=*) grep "^${a#*=} " "$journal" | cut -d' ' -f2-; exit 0 ;;
  zab-files-update*) cut -d' ' -f2- "$journal"; exit 0 ;;
esac; done
if [ -n "$FAKE_JOURNAL" ]; then printf '%s\\n' "$FAKE_JOURNAL"; exit 0; fi
line="Accepted publickey for $USER from 10.0.0.9 port 4242 ssh2: ED25519 $FAKE_LOGIN"
[ "$FAKE_LOGIN" = none ] || echo "$line"
""",
    # getent: 2 for no such user, as the real one; 1, a failure, when the test says so
    "getent": '#!/bin/sh\ncase " $FAIL " in *" getent-fails "*) exit 1 ;; esac\n'
    '[ -e "$ZAB_BOOTSTRAP_ROOT/useradd" ] || exit 2\n',
    "useradd": '#!/bin/sh\necho "$@" >> "$ZAB_BOOTSTRAP_ROOT/useradd"\n',
    "systemd-tmpfiles": '#!/bin/sh\necho "tmpfiles $*" >> "$ZAB_BOOTSTRAP_ROOT/calls"\n',
    "caddy": """#!/bin/sh
echo "caddy $*" >> "$ZAB_BOOTSTRAP_ROOT/calls"
said="Error: adapting config: unrecognized directive: x"
case " $FAIL " in *" validate "*) echo "$said" >&2; exit 1 ;; esac
""",
    # step 8's rename, which moves nothing when the test says so
    "mv": '#!/bin/sh\ncase " $FAIL $* " in *" mv "*authorized_keys.new*) exit 0 ;; esac\n'
    'case " $FAIL $* " in *" mv-caddy "*Caddyfile.new*) exit 1 ;; esac\n'
    'exec /usr/bin/mv "$@"\n',
    # files.css and the status, as Caddy would serve them once it runs
    "curl": """#!/bin/sh
echo "curl $*" >> "$ZAB_BOOTSTRAP_ROOT/calls"
for a; do url=$a; done
case $url in
  */_zab/files-host/request.json)
    case " $FAIL " in
      *" request "*) printf 000; exit 7 ;;
      *" request-cut "*) printf 404; exit 28 ;;  # the status line read, then no more in time
      *) printf 404 ;;
    esac ;;
  */_zab/static/files.css) case " $FAIL " in *" css "*) exit 22 ;; esac ;;
  */_zab/update/status.json) cat "$ZAB_BOOTSTRAP_ROOT/var/lib/zab-files-update/status/"* ;;
esac
""",
    # the helper's run, with no request: ready when it has no status yet (update.ready), or
    # the status left as it is, the last plan's end (#1132); with no request read, the same,
    # but it fails, saying why (update.main). Each run a new invocation, its ID the unit's
    # InvocationID from then on, which a start that systemd refuses (`unstarted`) leaves. The
    # timer on or off (timer-on); `show` failing once (show-fails); a run of the timer's under
    # way for the next `timer-run` polls, which a start joins: its invocation, and its result
    "systemctl": """#!/bin/sh
unit="$ZAB_BOOTSTRAP_ROOT/first-install-unit" load="$ZAB_BOOTSTRAP_ROOT/first-install-load"
case $* in "show -p "*" --value zab-files-first-install.service")  # step 1's, kept apart
  echo asked >> "$ZAB_BOOTSTRAP_ROOT/asked-unit"
  case " $FAIL " in *" unit-show-fails "*) exit 1 ;; esac
  state=$(cat "$unit" 2>/dev/null || echo inactive)
  case $3 in
    ActiveState) echo "$state" ;;
    LoadState) [ "$state" != inactive ] && echo loaded || cat "$load" 2>/dev/null ||
      echo not-found ;;
  esac
  exit 0 ;;
esac
echo "systemctl $*" >> "$ZAB_BOOTSTRAP_ROOT/calls"
case " $FAIL " in *" restart-caddy "*) [ "$*" != "restart caddy" ] || exit 1 ;; esac
run="$ZAB_BOOTSTRAP_ROOT/invocation" busy="$ZAB_BOOTSTRAP_ROOT/timer-run"
case $* in
  "show -p InvocationID --value zab-files-update.service")
    ! rm "$ZAB_BOOTSTRAP_ROOT/show-fails" 2>/dev/null || exit 1
    cat "$run" 2>/dev/null || echo; exit 0 ;;
  "show -p ActiveState --value zab-files-update.service")
    case " $FAIL " in *" state-fails "*) echo inactive; exit 1 ;; esac
    n=$(cat "$busy" 2>/dev/null || echo 0)
    [ "$n" -gt 0 ] && echo $((n - 1)) > "$busy" && echo activating || echo inactive; exit 0 ;;
  "stop zab-files-update.timer") rm -f "$ZAB_BOOTSTRAP_ROOT/timer-on"; exit 0 ;;
  "enable --now zab-files-update.timer") touch "$ZAB_BOOTSTRAP_ROOT/timer-on"; exit 0 ;;
  "start zab-files-update.service") ;;
  *) exit 0 ;;
esac
job="Job for zab-files-update.service failed because the control process exited with error code."
trap '[ $? = 0 ] || echo "$job" >&2' EXIT  # systemctl's own words of a start that failed
case " $FAIL " in *" unstarted "*) exit 1 ;; esac
[ "$(cat "$busy" 2>/dev/null || echo 0)" -eq 0 ] || { echo 0 > "$busy"; exit 1; }
printf '%032x\n' $(( $(wc -l < "$ZAB_BOOTSTRAP_ROOT/calls") )) > "$run"
case " $FAIL " in *" badid "*) echo not-an-id > "$run" ;; esac
log() { echo "$(cat "$run") zab-files-update: $*" >> "$ZAB_BOOTSTRAP_ROOT/helper-journal"; }
case " $FAIL " in *" helper "*) log "zab-files.service: not the release's copy"; exit 1 ;; esac
mkdir -p "$ZAB_BOOTSTRAP_ROOT/var/lib/zab-files-update/status"
status="$ZAB_BOOTSTRAP_ROOT/var/lib/zab-files-update/status/status.json"
[ -e "$status" ] || echo '{"version": 1, "plan": "", "phase": "ready"}' > "$status"
case " $FAIL " in *" request "*)
  log "the request's URL can't be read: Name or service not known"; exit 1 ;; esac
""",
    # step 7's wait for a run of the timer's, at once
    "sleep": "#!/bin/sh\n",
    # install: as the real one, without the owner and group a test can't give
    "install": """#!/bin/bash
args=()
while [ $# -gt 0 ]; do case $1 in -o|-g) shift 2 ;; *) args+=("$1"); shift ;; esac; done
exec /usr/bin/install "${args[@]}"
""",
}


def fingerprint(public: str) -> str:
    done = subprocess.run([KEYGEN, "-lf", "-"], input=public, capture_output=True,  # noqa: S603
                          text=True, check=True)  # fmt: skip
    return done.stdout.split()[1]


def keypair(tmp: Path, name: str) -> str:
    subprocess.run([KEYGEN, "-q", "-t", "ed25519", "-N", "", "-C", name, "-f",  # noqa: S603
                    tmp / name], check=True)  # fmt: skip
    return (tmp / f"{name}.pub").read_text().strip()


class Host:
    """A files host's `/` under `root`, running a release with the helper, its authorized_keys
    holding another key, the dedicated one and a comment."""

    signer = ""  # an OldHost's: the key its release's tags are signed with

    def __init__(self, tmp: Path) -> None:
        self.root, self.bin = tmp / "root", tmp / "bin"
        self.bin.mkdir()
        for name, text in FAKES.items():
            (self.bin / name).write_text(text)
            (self.bin / name).chmod(0o755)
        helper = self.root / "opt/zab-files/workshop/adminserver/files-host"
        shutil.copytree(HELPER, helper, ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "opt/zab-files/workshop/files").mkdir(parents=True)
        shutil.copy(ROOT / "workshop/files/Caddyfile", self.root / "opt/zab-files/workshop/files")
        for d in ("etc/zab-files", "etc/systemd/system", "etc/tmpfiles.d", "etc/caddy", "tmp",
                  "home/ubuntu/.ssh"):  # fmt: skip
            (self.root / d).mkdir(parents=True, exist_ok=True)
        shutil.copy(helper / "zab-files.service", self.root / "etc/systemd/system")
        self.caddyfile = self.root / "etc/caddy/Caddyfile"
        self.caddyfile.write_text("files.example.org {\n\treverse_proxy 127.0.0.1:8080\n}\n")
        self.dedicated = keypair(tmp, "zab-deployer")
        self.other = keypair(tmp, "an-old-laptop")
        self.keys = self.root / "home/ubuntu/.ssh/authorized_keys"
        self.keys.write_text(f"{self.other}\n# a comment\n{self.dedicated}\n")
        self.fp = fingerprint(self.dedicated)

    def run(
        self,
        login: str | None = None,
        fail: str = "",
        journal: str = "",
        umask: int = -1,
        locale: str = "",
        **values: str,
    ) -> subprocess.CompletedProcess:
        given = {"FILES_HOST": "files.example.org", "SCRATCH": "zab-scratch",
                 "REQUEST_URL": "https://admin.example.org/_zab/files-host/request.json",
                 "DEDICATED_FP": self.fp, "RELEASE": "v0.3.1",
                 "PUBLIC_REPO": "https://github.com/Example/zab.git", **values}  # fmt: skip
        script = BLOCK
        if self.signer:  # as the test files host's block: that key in SECURITY.md's key's place
            given.setdefault("ALLOWED", f"'t@example.org namespaces=\"git\" {self.signer}'")
            script = script.replace(MAINTAINER_FP, fingerprint(self.signer))
        for name, value in given.items():
            script, n = re.subn(rf"^{name}=.*$", f"{name}={value}", script, count=1, flags=re.M)
            assert n == 1, name
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": "/home/ubuntu", "USER": "ubuntu",
               "ZAB_BOOTSTRAP_ROOT": str(self.root), "FAKE_LOGIN": login or self.fp,
               "SSH_CONNECTION": "10.0.0.9 4242 10.0.0.1 22", "LANG": "C.UTF-8",
               "FAIL": fail, "FAKE_JOURNAL": journal, "TMPDIR": str(self.root / "tmp")}  # fmt: skip
        if locale:  # the login's, as ssh forwards it (SendEnv LANG LC_*)
            env["LANG"] = env["LC_ALL"] = locale
        # an interrupt or a hangup ends bash as at a terminal, whatever this test run inherited
        argv = ["/usr/bin/env", "--default-signal=INT,HUP", "/bin/bash", "-c", script]
        return subprocess.run(argv, env=env, capture_output=True, text=True,  # noqa: S603
                              check=False, timeout=60, umask=umask,
                              stdin=subprocess.DEVNULL)  # fmt: skip

    def calls(self) -> str:
        """What the fakes were called with, a line each."""
        path = self.root / "calls"
        return path.read_text() if path.exists() else ""


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def shaped(shown: str, said: str) -> bool:
    """Whether a paste's line `said` is the README's listed line `shown`: `…` and `<…>` stand
    for what differs; the timer's line by its start, since its status's words are the
    helper's, not the fake's."""
    if shown.startswith("ok: the timer, and "):
        return said.startswith("ok: the timer, and https://")
    shape = re.sub(r"<[^>]*>|…", ".+", re.escape(shown).replace(re.escape("…"), "…"))
    return bool(re.fullmatch(shape.replace(r"\<", "<").replace(r"\>", ">"), said))


def test_the_bootstrap_installs_the_helper_and_keeps_the_dedicated_key_alone(host):
    done = host.run()
    assert done.returncode == 0, done.stdout + done.stderr
    oks = [line for line in done.stdout.splitlines() if line.startswith("ok: ")]
    assert len(oks) == 9, done.stdout
    # the README's listing for a host that has the helper, whole (#1155's review, N4): every
    # line of the paste's, in order, by its shape; `Created symlink …`, systemctl's own at the
    # timer's first enable, which the fake's systemctl doesn't print, by the block's command
    part = README[README.index("On a host that has the helper, it prints these lines.") :]
    listing = re.search(r"```text\n(.*?)```", part, re.S)[1].splitlines()
    symlink = "Created symlink /etc/systemd/system/timers.target.wants/zab-files-update.timer → …"
    assert listing.count(symlink) == 1 and "systemctl enable --now zab-files-update.timer" in BLOCK
    listing.remove(symlink)
    said = done.stdout.splitlines()
    assert len(listing) == len(said), (listing, said)
    for shown, line in zip(listing, said, strict=True):
        assert shaped(shown, line), (shown, line)
    pub = (host.root / "etc/zab-files/selftest/id_ed25519.pub").read_text()
    assert done.stdout.rstrip("\n").endswith(pub.rstrip("\n"))  # the one key printed, public
    assert "PRIVATE KEY" not in done.stdout
    assert host.keys.read_text() == host.dedicated + "\n"
    assert host.other in (host.keys.parent / "authorized_keys.before-bootstrap").read_text()
    toml = (host.root / "etc/zab-files/update.toml").read_text()
    assert toml == ('host = "files.example.org"\nrelease = "final"\n'
                    'repo = "https://github.com/Example/zab.git"\n'
                    'request = "https://admin.example.org/_zab/files-host/request.json"\n'
                    'scratch = "zab-scratch"\n')  # fmt: skip
    signers = (host.root / "etc/zab-files/allowed_signers").read_text()
    assert signers.strip() in SECURITY
    for unit in ("zab-files-update.service", "zab-files-update.timer"):
        assert (host.root / "etc/systemd/system" / unit).read_bytes() == (
            HELPER / unit
        ).read_bytes()
    calls = (host.root / "calls").read_text().splitlines()
    assert "systemctl enable --now zab-files-update.timer" in calls
    assert "systemctl restart zab-files" not in calls  # the unit was the privileged copy already
    assert "files.example.org {" in (host.root / "etc/caddy/Caddyfile").read_text()
    assert "systemctl restart caddy" in calls and "systemctl reload caddy" not in calls  # admin off
    assert any(c.startswith("curl ") and c.endswith("/_zab/update/status.json") for c in calls)
    assert "--user-group" in (host.root / "useradd").read_text()
    # zab-files-selftest reaches its key by name; /etc/zab-files still lists to no one
    assert (host.root / "etc/zab-files").stat().st_mode & 0o777 == 0o711


def test_the_bootstrap_runs_again_and_changes_nothing(host):
    assert host.run().returncode == 0
    key = (host.root / "etc/zab-files/selftest/id_ed25519").read_bytes()
    again = host.run()
    assert again.returncode == 0, again.stdout + again.stderr
    assert (host.root / "etc/zab-files/selftest/id_ed25519").read_bytes() == key
    assert host.keys.read_text() == host.dedicated + "\n"
    assert (host.root / "useradd").read_text().count("zab-files-selftest") == 1
    assert (
        "systemctl restart caddy"
        not in (host.root / "calls")
        .read_text()
        .split("systemctl start zab-files-update.service")[-1]
    )  # the second run restarted no Caddy
    assert "ok: Caddy runs the release's Caddyfile already, and serves files.css" in again.stdout


def test_a_paste_again_with_the_files_host_not_answering_stops_there(host):
    """#1144: a Caddyfile that is the release's already proves no service. files.css is
    asked for on that way too, before the timer and authorized_keys: never a bootstrap ended
    `ok` on a host that is down."""
    assert host.run().returncode == 0
    host.keys.write_text(f"{host.other}\n{host.dedicated}\n")
    before = (host.root / "calls").read_text()
    again = host.run(fail="css")
    said = "but https://files.example.org/_zab/static/files.css doesn't answer"
    assert again.returncode == 1 and said in again.stdout, again.stdout + again.stderr
    after = (host.root / "calls").read_text().removeprefix(before)
    assert "systemctl" not in after  # step 7 never started: no timer, no run of the helper
    assert host.keys.read_text() == f"{host.other}\n{host.dedicated}\n"


def test_a_session_of_another_key_changes_nothing(host):
    """The lockout guard: a session logged in with another key than the dedicated one stops
    before anything changes, authorized_keys first."""
    before = host.keys.read_text()
    done = host.run(login=fingerprint(host.other))
    assert done.returncode != 0 and "stopped: this session logged in with" in done.stdout
    assert host.keys.read_text() == before
    assert not (host.root / "etc/zab-files/update.toml").exists()
    assert not (host.root / "useradd").exists()


def test_a_dedicated_key_authorized_keys_lacks_stops_before_anything(host):
    host.keys.write_text(f"{host.other}\n")
    done = host.run()
    assert "holds the dedicated key 0 times, not once" in done.stdout
    assert host.keys.read_text() == f"{host.other}\n"


@pytest.mark.parametrize(
    ("values", "said"),
    [
        ({"ALLOWED": f"'x@example.org namespaces=\"git\" {OTHER_KEY}'"},
         "ALLOWED is not SECURITY.md's line"),
        ({"REQUEST_URL": "http://10.0.0.1/request.json"}, "https (http on an rc test host alone)"),
        ({"DEDICATED_FP": "SHA256:short"}, "DEDICATED_FP="),
    ],
)  # fmt: skip
def test_values_that_dont_hold_stop_before_anything(host, values, said):
    before = host.keys.read_text()
    done = host.run(**values)
    assert done.returncode != 0 and said in done.stdout, done.stdout + done.stderr
    assert host.keys.read_text() == before


def test_an_rc_test_host_takes_a_plain_http_request(host):
    done = host.run(RELEASE_KIND="rc", REQUEST_URL="http://10.0.0.1/_zab/files-host/request.json")
    assert done.returncode == 0, done.stdout + done.stderr
    toml = (host.root / "etc/zab-files/update.toml").read_text()
    assert 'release = "rc"\n' in toml and toml.endswith("allow_http_request = true\n")


def test_the_allowed_signers_line_and_its_fingerprint_are_security_mds():
    (line,) = re.findall(r"^ALLOWED='(.*)'$", BLOCK, re.M)
    assert f"\n{line}\n" in SECURITY
    (fp,) = re.findall(r"SHA256:[A-Za-z0-9+/]{43}", BLOCK)
    assert f"Its fingerprint is `{fp}`" in SECURITY


def test_the_bootstrap_writes_an_update_toml_the_helper_reads(host):
    """The helper's own reader takes what the bootstrap writes."""
    import importlib.util
    import sys

    assert host.run().returncode == 0
    spec = importlib.util.spec_from_file_location("files_host_update_b", HELPER / "update.py")
    upd = importlib.util.module_from_spec(spec)
    sys.modules["files_host_update_b"] = upd
    spec.loader.exec_module(upd)
    config = upd.settings(upd.Paths(prefix=str(host.root)))
    assert (config.host, config.release, config.scratch) == ("files.example.org", "final",
                                                             "zab-scratch")  # fmt: skip
    assert os.stat(host.root / "etc/zab-files/update.toml").st_mode & 0o777 == 0o644


def test_a_session_sshds_log_doesnt_name_changes_nothing(host):
    before = host.keys.read_text()
    done = host.run(login="none")
    assert "stopped: this session logged in with a key sshd's log doesn't name" in done.stdout
    assert host.keys.read_text() == before


def test_the_session_is_found_among_others_by_its_address_and_port(host):
    """#1124's review, B3: sshd's journal holds other sessions: another key from this address
    on a port of which this one's is a prefix, another user on this port, a later login. The
    line of this connection, user, address and port, decides."""
    other = fingerprint(host.other)
    lines = [
        f"Accepted publickey for ubuntu from 10.0.0.9 port 4242 ssh2: ED25519 {host.fp}",
        f"Accepted publickey for ubuntu from 10.0.0.9 port 424 ssh2: ED25519 {other}",
        f"Accepted publickey for root from 10.0.0.9 port 4242 ssh2: ED25519 {other}",
        f"Accepted publickey for ubuntu from 10.0.0.99 port 4242 ssh2: ED25519 {other}",
    ]
    done = host.run(journal="\n".join(lines))
    assert done.returncode == 0, done.stdout + done.stderr


def test_another_keys_login_of_this_connection_stops_whatever_else_the_journal_holds(host):
    """This connection logged in with another key; the dedicated key's login was another
    connection's (a later port): stopped, nothing changed."""
    other = fingerprint(host.other)
    lines = [
        f"Accepted publickey for ubuntu from 10.0.0.9 port 4242 ssh2: ED25519 {other}",
        f"Accepted publickey for ubuntu from 10.0.0.9 port 4243 ssh2: ED25519 {host.fp}",
    ]
    before = host.keys.read_text()
    done = host.run(journal="\n".join(lines))
    assert f"stopped: this session logged in with {other}" in done.stdout
    assert host.keys.read_text() == before


@pytest.mark.parametrize(
    ("fail", "said"),
    [
        ("validate", "the new Caddyfile doesn't validate: Error: adapting config"),
        (
            "restart-caddy",
            "nor restart with the old one, which is back",
        ),
        ("css", "Caddy didn't serve files.css with the new Caddyfile: the old one is back"),
    ],
)
def test_a_caddy_that_fails_keeps_or_gets_back_its_old_file_and_nothing_after_changes(
    host, fail, said
):
    """#1124's review, B1, B3: the old Caddyfile stays, or comes back and Caddy restarts with
    it; the block stops, saying why, before the timer and authorized_keys."""
    old, keys = host.caddyfile.read_text(), host.keys.read_text()
    done = host.run(fail=fail)
    assert done.returncode != 0 and said in done.stdout, done.stdout + done.stderr
    assert host.caddyfile.read_text() == old and host.keys.read_text() == keys
    assert "enable --now zab-files-update.timer" not in (host.root / "calls").read_text()


def test_a_first_helper_run_with_no_status_stops_before_authorized_keys(host):
    keys = host.keys.read_text()
    done = host.run(fail="helper")
    assert "zab-files-update.service failed, and not for its request's URL" in done.stdout
    assert host.keys.read_text() == keys


@pytest.mark.parametrize(
    ("phase", "ok"),
    [("refused", True), ("rolled back: cut", True), ("broken", False), ("switching", False)],
)
def test_a_rerun_takes_a_status_whose_last_plan_ended_and_no_broken_one(host, phase, ok):
    """#1132: the helper's run with no request leaves the status as the last plan ended it, so
    a re-run (a new FILES_HOST, say) after a refused plan goes on; a broken helper, or a run
    under way, still stops it before authorized_keys."""
    assert host.run().returncode == 0
    status = host.root / "var/lib/zab-files-update/status/status.json"
    status.write_text(f'{{"version": 1, "plan": "P-3", "phase": "{phase}"}}\n')
    host.keys.write_text(f"{host.other}\n{host.dedicated}\n")
    again = host.run()
    assert (again.returncode == 0) is ok, again.stdout + again.stderr
    if ok:
        assert f'"phase": "{phase}"' in again.stdout
        assert host.keys.read_text() == host.dedicated + "\n"
    else:
        assert "says no ready helper" in again.stdout
        assert host.keys.read_text() == f"{host.other}\n{host.dedicated}\n"


UNREAD = "the request's URL can't be read: Name or service not known"


@pytest.mark.parametrize("fail", ["helper", "unstarted", "badid request", "request"])
def test_a_rerun_takes_a_last_plans_end_after_its_own_run_alone(host, fail):
    """#1134's Codex rounds 1 to 3: a status a plan before ended (`refused`) is taken after a
    run that failed only to read its request (the admin server not answering), and said so;
    never on a run before's words (the first run's, here), whether this run failed otherwise,
    systemd started none, or named it with no invocation ID (#1134's re-review, N1): that stops
    before authorized_keys (#1137, N1), and the timer runs again."""
    assert host.run(fail="request").returncode == 0
    status = host.root / "var/lib/zab-files-update/status/status.json"
    status.write_text('{"version": 1, "plan": "P-3", "phase": "refused"}\n')
    host.keys.write_text(f"{host.other}\n{host.dedicated}\n")
    again = host.run(fail=fail)
    assert (host.root / "timer-on").exists()
    if fail != "request":
        assert again.returncode != 0
        assert "failed, and not for its request's URL" in again.stdout, again.stdout
        assert host.keys.read_text() == f"{host.other}\n{host.dedicated}\n"
    else:
        assert again.returncode == 0, again.stdout + again.stderr
        assert '"phase": "refused"} (its run couldn\'t read its request' in again.stdout
        assert host.keys.read_text() == host.dedicated + "\n"


def test_a_baseline_systemctl_cant_name_stops(host):
    """#1134's Codex round 3: BEFORE must be read; a refused start would otherwise leave RUN at
    a run before's, whose words (a request it couldn't read) the block took."""
    assert host.run(fail="request").returncode == 0
    (host.root / "show-fails").touch()
    host.keys.write_text(f"{host.other}\n{host.dedicated}\n")
    again = host.run(fail="unstarted")
    assert "systemctl can't name zab-files-update.service's last run" in again.stdout, again.stdout
    assert host.keys.read_text() == f"{host.other}\n{host.dedicated}\n"
    assert (host.root / "timer-on").exists()


@pytest.mark.parametrize(("polls", "ok"), [(2, True), (61, False)])
def test_a_paste_during_a_timer_run_waits_for_it_to_end(host, polls, ok):
    """#1134's live finding 7243593059: a paste while a run of the timer's is under way (one that
    can't read its request either) went on to read BEFORE, and its start joined that run, the
    same invocation: a stop. Now the timer stops, the run ends, and then BEFORE is read and
    this step's own start runs (#1134's re-review, N2); a run under way a minute on stops it,
    and the timer runs again either way."""
    assert host.run(fail="request").returncode == 0
    (host.root / "invocation").write_text("a" * 32 + "\n")
    with (host.root / "helper-journal").open("a") as journal:
        journal.write(f"{'a' * 32} zab-files-update: {UNREAD}\n")
    (host.root / "timer-run").write_text(f"{polls}\n")
    host.keys.write_text(f"{host.other}\n{host.dedicated}\n")
    before = len((host.root / "calls").read_text().splitlines())
    again = host.run(fail="request")
    assert (host.root / "timer-on").exists()
    if not ok:
        assert "still under way after a minute" in again.stdout, again.stdout
        assert host.keys.read_text() == f"{host.other}\n{host.dedicated}\n"
        return
    assert again.returncode == 0, again.stdout + again.stderr
    assert host.keys.read_text() == host.dedicated + "\n"
    calls = [c for c in (host.root / "calls").read_text().splitlines()[before:]
             if c.startswith("systemctl") and "zab-files-update" in c]  # fmt: skip
    state = "systemctl show -p ActiveState --value zab-files-update.service"
    assert calls[:6] == ["systemctl stop zab-files-update.timer", state, state, state,
                         "systemctl show -p InvocationID --value zab-files-update.service",
                         "systemctl start zab-files-update.service"]  # fmt: skip


def test_a_last_authorized_keys_line_with_no_newline_is_read(host):
    """#1124's review, N2: the dedicated key, last, with no trailing newline, is found."""
    host.keys.write_text(f"{host.other}\n{host.dedicated}")
    done = host.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.keys.read_text() == host.dedicated + "\n"


@pytest.mark.parametrize(
    ("values", "said"),
    [
        ({"SCRATCH": ".."}, "SCRATCH='..'"),
        ({"FILES_HOST": "a..b"}, "FILES_HOST='a..b'"),
        ({"FILES_HOST": "-a.example.org"}, "FILES_HOST='-a.example.org'"),
        ({"REQUEST_URL": "https://admin.example.org/x%22y"}, "REQUEST_URL="),
        ({"PUBLIC_REPO": "https://github.com/Example/zab"}, "PUBLIC_REPO="),
    ],
)
def test_values_are_checked_as_strictly_as_the_helper_checks_them(host, values, said):
    """#1124's review, N3: before anything changes."""
    done = host.run(**values)
    assert done.returncode != 0 and said in done.stdout, done.stdout + done.stderr
    assert not (host.root / "etc/zab-files/update.toml").exists()


def test_an_unreadable_request_url_is_a_warning_naming_it(host):
    """#1124's re-review, N2: a REQUEST_URL that answers nothing is said, not `ok`, since
    update.toml can't change once port 22 is closed; 404, no request served, is `ok`."""
    done = host.run()
    assert "ok: https://admin.example.org/_zab/files-host/request.json answers 404" in done.stdout
    done = host.run(fail="request")
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"phase": "ready"} (its run couldn\'t read its request' in done.stdout
    assert ("warning: https://admin.example.org/_zab/files-host/request.json answers 000, not "
            "404") in done.stdout  # fmt: skip


def test_the_journals_line_is_this_connections_whole_port_and_the_last(host):
    """#1124's re-review, N4: a later login from this address on port 42420 (of which this
    connection's 4242 is a prefix), and an earlier one on this very port (reused), each with
    another key: this connection's line decides."""
    other = fingerprint(host.other)
    lines = [
        f"Accepted publickey for ubuntu from 10.0.0.9 port 4242 ssh2: ED25519 {other}",
        f"Accepted publickey for ubuntu from 10.0.0.9 port 4242 ssh2: ED25519 {host.fp}",
        f"Accepted publickey for ubuntu from 10.0.0.9 port 42420 ssh2: ED25519 {other}",
    ]
    done = host.run(journal="\n".join(lines))
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_rerun_keeps_the_first_runs_backup_of_authorized_keys(host):
    """#1124's re-review, N4: step 8 rewrites once; the backup keeps the keys as they were."""
    before = host.keys.read_text()
    assert host.run().returncode == 0 and host.run().returncode == 0
    backup = host.keys.with_name("authorized_keys.before-bootstrap")
    assert backup.read_text() == before and host.other in backup.read_text()


def test_an_authorized_keys_that_isnt_the_dedicated_key_alone_after_step_8_stops(host):
    """#1124's re-review, N4: step 8's own check, with a `mv` that moves nothing."""
    done = host.run(fail="mv")
    assert "authorized_keys: not the dedicated key alone" in done.stdout, done.stdout + done.stderr


def test_a_rerun_after_caddy_failed_keeps_the_original_caddyfile_as_its_backup(host):
    """#1124's re-review, M2: the first run's backup is the original; a rerun never copies
    another file over it, and the Caddyfile is replaced by a rename, never left half written."""
    old = host.caddyfile.read_text()
    assert host.run(fail="css").returncode != 0
    backup = host.caddyfile.with_name("Caddyfile.before-bootstrap")
    host.caddyfile.write_text("truncated")  # whatever a failure might have left
    assert host.run(fail="css").returncode != 0
    assert backup.read_text() == old and host.caddyfile.read_text() == old
    assert not host.caddyfile.with_name("Caddyfile.new").exists()


def test_a_caddyfile_that_cant_be_renamed_into_place_leaves_no_new_file(host):
    """#1129's review, n2: the trap removes Caddyfile.new as well as the temporary file."""
    old = host.caddyfile.read_text()
    done = host.run(fail="mv-caddy")
    assert "can't be replaced" in done.stdout, done.stdout + done.stderr
    assert host.caddyfile.read_text() == old
    assert not host.caddyfile.with_name("Caddyfile.new").exists()


# --- a host without the helper (#1139) --------------------------------------------------------


def git(repo: Path, *args: str) -> str:
    """git in `repo`, with no configuration or GIT_* variable of the caller's."""
    argv = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.org",
            "-c", "commit.gpgSign=false", "-c", "tag.gpgSign=false", *args]  # fmt: skip
    env = {"PATH": "/usr/bin:/bin", "HOME": str(repo), "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}  # fmt: skip
    return subprocess.run(argv, env=env, capture_output=True, text=True,  # noqa: S603
                          check=True).stdout.strip()  # fmt: skip


class OldHost(Host):
    """A files host of v0.2.19's layout: no `workshop/adminserver` in its release, its own unit;
    and the public repository, holding what the block takes of a release (`TAKEN`) and a
    `pyproject.toml`, with v0.3.1 tagged as `tag` says."""

    def __init__(
        self, tmp: Path, tag: str = "signed", attributes: str = "", link: str = "",
        lacks: str = "", first: str = "",
    ) -> None:  # fmt: skip
        super().__init__(tmp)
        shutil.rmtree(self.root / "opt/zab-files/workshop/adminserver")
        self.version = self.root / "opt/zab-files/src/zab/__init__.py"  # what runs: v0.2.19
        self.version.parent.mkdir(parents=True)
        self.version.write_text('"""zab."""\n\n__version__ = "0.2.19"\n')
        self.unit = self.root / "etc/systemd/system/zab-files.service"
        self.unit.write_text("[Service]\nExecStart=/the/running/one\n")
        self.signer = " ".join(keypair(tmp, "signer").split()[:2])
        self.public = self.root / "public.git"
        for rel in TAKEN:
            (self.public / rel).parent.mkdir(parents=True, exist_ok=True)
            if (ROOT / rel).is_dir():
                shutil.copytree(ROOT / rel, self.public / rel,
                                ignore=shutil.ignore_patterns("__pycache__"))  # fmt: skip
            else:
                shutil.copy(ROOT / rel, self.public / rel)
        if attributes:  # a release whose .gitattributes would change what an archive gives
            (self.public / ".gitattributes").write_text(attributes)
            with (self.public / SUBST).open("a") as f:
                f.write("# $Format:%H$\n")
        if link:  # a release with a link among the helper's files, to a file of the host's
            (self.public / "workshop/adminserver/files-host" / link).symlink_to("/etc/hostname")
        if lacks:  # a release before that file was the helper's
            (self.public / "workshop/adminserver/files-host" / lacks).unlink()
        if first:  # a release whose first.py is another
            (self.public / "workshop/adminserver/files-host/first.py").write_text(first)
        version = "9.9.9" if tag == "another version" else "0.3.1"
        (self.public / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
        git(self.root, "init", "-q", str(self.public))
        git(self.public, "add", "-A")
        git(self.public, "commit", "-q", "-m", "a release")
        key = tmp / ("an-old-laptop" if tag == "another signer" else "signer")
        sign = ["-c", "gpg.format=ssh", "-c", f"user.signingkey={key}", "tag", "-s", "-m", "t"]
        if tag == "lightweight":
            git(self.public, "tag", "v0.3.1")
        elif tag == "unsigned":
            git(self.public, "tag", "-a", "-m", "t", "v0.3.1")
        elif tag == "renamed":
            git(self.public, *sign, "v0.3.0")
            git(self.public, "update-ref", "refs/tags/v0.3.1", "refs/tags/v0.3.0")
        elif tag == "tree":  # signed, of the commit's tree: its pyproject.toml and first.py read
            git(self.public, *sign, "v0.3.1", "HEAD^{tree}")  # as a commit's would
        elif tag != "none":
            git(self.public, *sign, "v0.3.1")

    def unchanged(self) -> None:
        """Nothing of the host was changed, and nothing of the block's is left."""
        assert sorted(p.name for p in (self.root / "opt").iterdir()) == ["zab-files"]
        assert not (self.root / "opt/zab-files/workshop/adminserver").exists()
        assert sorted(p.name for p in (self.root / "etc/zab-files").iterdir()) == []
        assert sorted(p.name for p in self.unit.parent.iterdir()) == ["zab-files.service"]
        assert self.other in self.keys.read_text() and "caddy" not in self.calls()
        assert not (self.root / "var").exists() and not (self.root / "useradd").exists()
        assert list((self.root / "tmp").iterdir()) == []  # the fetched tag's repository, gone

    def ran(self) -> int:
        """How many times root ran first.py."""
        return sum(line.startswith("first.py ") for line in self.calls().splitlines())


@pytest.fixture
def old(tmp_path):
    return OldHost(tmp_path)


def test_a_host_without_the_helper_gets_the_release_in_two_pastes(old):
    """The first paste verifies the tag, makes the selftest's key, and stops with it while it
    can't push; the second installs the release through its own helper, from the copy the
    block took of the verified tag, then goes on as on a host that had the helper."""
    first = old.run(fail="nopush")
    tag = git(old.public, "rev-parse", "refs/tags/v0.3.1")
    commit = git(old.public, "rev-parse", "v0.3.1^{commit}")
    mark = old.root / MARK
    pub = (old.root / "etc/zab-files/selftest/id_ed25519.pub").read_text()
    assert first.returncode == 1, first.stdout + first.stderr
    assert first.stdout.splitlines() == [
        "ok: the values, and the running release has no update helper: v0.3.1 is installed first",
        f"ok: this session's key is the dedicated key, {old.fp}",
        f"ok: v0.3.1 is tag {tag} of commit {commit}, signed by ALLOWED's key",
        "ok: zab-files-selftest and its key",
        "ok: update.toml and allowed_signers",
        "the selftest's deploy key, for zab-scratch's deploy keys, with write access:",
        pub.strip(),
        "stopped: that key can't push to zab-scratch yet: add it on GitHub (the repository's "
        "Settings, Deploy keys, Allow write access), then paste again",
    ]
    script = rf"{mark}/release\.\w{{8}}/workshop/adminserver/files-host/first\.py"
    assert re.fullmatch(rf"first\.py -I -B -S {script} v0\.3\.1 {tag}\n", old.calls())
    assert "PRIVATE KEY" not in first.stdout + first.stderr
    assert list(mark.iterdir()) == []  # nothing was tried: its copy went, the mark stays
    assert not (old.root / "opt/zab-files.old").exists() and old.other in old.keys.read_text()
    second = old.run()
    assert second.returncode == 0, second.stdout + second.stderr
    oks = [line for line in second.stdout.splitlines() if line.startswith("ok: ")]
    assert len(oks) == 12 and oks[5] == "ok: v0.3.1 runs, installed by its own helper"
    assert oks[:5] == first.stdout.splitlines()[:5] and not mark.exists()
    assert old.ran() == 2
    assert "first install: switched and checked" in second.stderr
    assert (old.unit.parent / "zab-files-update.timer").exists()
    assert "systemctl restart zab-files\n" not in old.calls()  # the helper's switch restarted it
    assert old.keys.read_text() == old.dedicated + "\n"
    assert list((old.root / "tmp").iterdir()) == []
    # the key pushed just now, so nothing says to add it again (#1145): the line says that it
    # pushes, which is what first.py saw, and no more
    assert second.stdout.splitlines()[-1] == (
        "ok: the selftest's deploy key pushes to zab-scratch already")  # fmt: skip
    # the README's listing of the second paste, whole (#1149): its `ok:` lines are the paste's,
    # in order, each by its shape (`…` and `<…>` for what differs); the status's, whose words
    # are the helper's and not the fake's here, by its start
    # (#1155's review, N5: five lines, the first paste's but `ok: python3-venv, …`)
    head = "The second paste prints the first paste's lines up to `ok: update.toml and allowed_"
    listing = re.search(re.escape(head) + r".*?, five, but not `ok: python3-venv, …`, which only "
                        r"a paste that installed it prints; then:\n\n```text\n(.*?)```", README,
                        re.S)[1].splitlines()  # fmt: skip
    assert first.stdout.splitlines()[4] == "ok: update.toml and allowed_signers"
    oks = [line for line in listing if line.startswith("ok: ")]
    seen = [line for line in second.stdout.splitlines()[5:] if line.startswith("ok: ")]
    assert len(oks) == len(seen) == 7 and oks[-1] == (
        "ok: the selftest's deploy key pushes to <scratch> already")  # fmt: skip
    for shown, said in zip(oks, seen, strict=True):
        assert shaped(shown, said), (shown, said)
    assert "Created symlink /etc/systemd/system/timers.target.wants/zab-files-update.timer" in (
        "\n".join(listing))  # systemctl's own line, at the timer's first enable  # fmt: skip
    assert pub.strip() not in second.stdout
    third = old.run()  # and a paste after it: the host has the helper
    assert third.returncode == 0, third.stdout + third.stderr
    assert third.stdout.startswith("ok: the values, and the running release has the helper\n")
    assert third.stdout.splitlines()[-2:] == [
        "the selftest's deploy key, for zab-scratch's deploy keys, with write access, unless "
        "it is there already:", pub.strip()]  # fmt: skip
    assert old.ran() == 2


@pytest.mark.parametrize(
    ("tag", "said"),
    [
        ("lightweight", "v0.3.1: a lightweight tag, which has no signature"),
        ("unsigned", "v0.3.1: not signed by ALLOWED's key"),
        ("another signer", "v0.3.1: not signed by ALLOWED's key"),
        ("renamed", "refs/tags/v0.3.1 holds a tag object named otherwise"),
        ("another version", "v0.3.1: its pyproject.toml has another version"),
        ("none", "the fetch of v0.3.1 from"),
        ("tree", "v0.3.1: not a tag of a commit"),
    ],
)
def test_a_tag_that_doesnt_verify_stops_the_block_with_nothing_changed(tmp_path, tag, said):
    """Before anything changes: no user, no key, no update.toml, nothing taken of the tag, and
    first.py never run. A signed tag of a tree is refused by its `type` alone: its object's ID
    has a commit's form, and the version, first.py and the archive would all read from it."""
    host = OldHost(tmp_path, tag)
    done = host.run()
    assert done.returncode == 1 and f"stopped: {said}" in done.stdout, done.stdout + done.stderr
    host.unchanged()
    assert host.ran() == 0


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"RELEASE": "0.3.1"}, "RELEASE='0.3.1'"),
        ({"RELEASE": "v0.3.1rc1"}, "RELEASE='v0.3.1rc1': a release candidate, and RELEASE_KIND"),
    ],
)
def test_a_release_or_a_host_the_block_cant_take_stops_it_with_nothing_changed(old, change, said):
    """Another kind of release than RELEASE_KIND, as a name that isn't one, is refused with the
    values."""
    done = old.run(**change)
    assert done.returncode == 1 and f"stopped: {said}" in done.stdout, done.stdout + done.stderr
    old.unchanged()


#: The line the block says when it installed python3-venv (#1149).
VENV_INSTALLED = "ok: python3-venv, installed from the distribution's archive"


def test_a_host_without_python3_venv_gets_it_once_the_tag_and_the_floor_hold(tmp_path):
    """#1149: where python3-venv is missing, the block installs it, as root, from the
    distribution's archive, with the update by hand's own command (step 2), and asks dpkg-query
    again before it goes on. Only after the tag and the floor: a tag that doesn't verify stops
    the block first, with nothing installed."""
    host = OldHost(tmp_path, "unsigned")
    done = host.run(fail="novenv")
    assert done.returncode == 1 and "not signed by ALLOWED's key" in done.stdout, done.stdout
    assert "apt-get" not in host.calls()
    host.unchanged()
    (tmp_path / "another").mkdir()
    old = OldHost(tmp_path / "another")
    done = old.run(fail="novenv nopush")
    out = done.stdout.splitlines()
    assert done.returncode == 1 and out[3] == VENV_INSTALLED, done.stdout + done.stderr
    assert (
        out[2].startswith("ok: v0.3.1 is tag ") and out[4] == "ok: zab-files-selftest and its key"
    )
    assert [line for line in old.calls().splitlines() if line.startswith("apt-get")] == [
        "apt-get update -q",
        "apt-get install -y -q -o DPkg::Lock::Timeout=300 python3-venv",
    ]
    assert "DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l" in flat(BLOCK)
    step2 = README[
        README.index("### 2. `python3-venv` (A)") : README.index("### 3. Stage the code")
    ]
    assert "apt-get install -y -q -o DPkg::Lock::Timeout=300 python3-venv" in flat(step2)
    again = old.run(fail="novenv")  # it is there now: nothing said of it
    assert again.returncode == 0 and VENV_INSTALLED not in again.stdout, again.stdout


def test_a_held_python3_venv_is_installed_and_no_apt_runs(old):
    """Codex's review of #1155: a held package's whole status is `hold ok installed`, which
    the block took for a package missing, and ran apt for. It asks the package's own state
    (`${db:Status-Status}`, `installed`), whatever its selection."""
    done = old.run(fail="held nopush")
    assert done.returncode == 1 and "that key can't push" in done.stdout, done.stdout
    assert "apt-get" not in old.calls() and VENV_INSTALLED not in done.stdout
    assert BLOCK.count("dpkg-query -W -f='${db:Status-Status}' python3-venv") == 2


def test_an_apt_get_that_fails_stops_the_block_before_the_first_install(old):
    """apt's own lines say why (its lock, the archive, the disk); the block's line says that
    the first install hasn't started (the release's `first.py --unit` and `--floor` have run,
    as `ubuntu`: Codex's review of #1155, round 2), and steps 3 and 4 haven't."""
    done = old.run(fail="novenv apt-fails")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == (
        "stopped: python3-venv isn't installed, and apt-get couldn't install it, as its lines "
        "above say: the first install hasn't started; paste again once apt works")  # fmt: skip
    assert "E: Could not get lock" in done.stderr and old.ran() == 0
    old.unchanged()
    # the README's entry for it, by the block's words (#1155's review, N4), and what apt's lock
    # does: `update` stops at once, `install` waits for dpkg's (N1)
    entry = "**`stopped: python3-venv isn't installed, and apt-get couldn't install it …`**"
    assert entry in WORDS and "**`… though apt-get ended well`**" in WORDS
    assert ("`apt-get update` stops at once while another apt holds the lists' lock; the install "
            "waits up to 300 s for dpkg's") in WORDS  # fmt: skip


#: The README's text, its lines joined: what its entries quote, wherever a line breaks.
WORDS = " ".join(README.split())
#: The block's line after first.py's exit, neither 0 nor 3, up to the exit's number.
STOPPED = "stopped: the first install of v0.3.1 stopped with exit"


def test_a_first_install_that_fails_stops_the_block_and_the_next_paste_goes_on(old):
    """first.py said why, and left what ran serving: nothing after it changes (no unit of the
    helper's, no Caddyfile, authorized_keys as it was), and a paste again installs."""
    caddyfile, keys = old.caddyfile.read_text(), old.keys.read_text()
    done = old.run(fail="refused")
    assert done.returncode == 1 and "first install: the selftest failed" in done.stderr
    assert f"{STOPPED} 1: first.py's own line above" in done.stdout
    assert sorted(p.name for p in old.unit.parent.iterdir()) == ["zab-files.service"]
    assert old.caddyfile.read_text() == caddyfile and old.keys.read_text() == keys
    assert not (old.root / "opt/zab-files.old").exists()
    # the mark stays, with what root ran: what the block takes of the tag, and no more
    (copy,) = (old.root / MARK).glob("release.*")
    assert sorted(str(p.relative_to(copy)) for p in copy.rglob("*") if p.is_file()) == sorted(
        str(p.relative_to(old.public)) for p in old.public.rglob("*")
        if p.is_file() and ".git" not in p.parts and p.name != "pyproject.toml")  # fmt: skip
    assert (old.root / "var/lib/zab-files-update").stat().st_mode & 0o777 == 0o711
    # zab-files-selftest's ssh reads GitHub's host keys there (staged.KNOWN_HOSTS)
    hosts = copy / "workshop/adminserver/github-known-hosts"
    assert hosts.is_file() and {p.stat().st_mode & 0o777 for p in hosts.parents[:4]} == {0o755}
    # the next paste takes a copy of its own, and leaves this one, which an install that a
    # paste before began, and that still ran, would be reading (#1145)
    (copy / "in-use").write_text("by an install still at work\n")
    assert old.run(fail="refused").returncode == 1 and (copy / "in-use").exists()
    assert len(list((old.root / MARK).glob("release.*"))) == 2
    again = old.run()
    assert again.returncode == 0, again.stdout + again.stderr
    assert old.keys.read_text() == old.dedicated + "\n" and not (old.root / MARK).exists()


@pytest.mark.parametrize(("fail", "code"), [("refused", 1), ("down", 1), ("killed", 137)])
def test_after_first_py_ends_otherwise_the_block_claims_nothing_of_the_release(old, fail, code):
    """An exit of first.py's that is neither 0 nor 3 says nothing of where the release is:
    first.py ends 1 with it in place too (`… is installed here, but zab-files doesn't pass its
    checks`; the push check of a release that runs already; another run's lock, whose install
    may have switched), and a kill comes after the switch as well as before. The block's line
    names the exit and first.py's own line, and says neither that the release is installed
    nor that it isn't: no step after first.py was run."""
    done = old.run(fail=fail)
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1, done.stdout + done.stderr
    assert last == (f"{STOPPED} {code}: first.py's own line above, if it printed one, says why. "
                    "No step after it was run. Paste again once what that line names is put "
                    "right, or has ended")  # fmt: skip
    assert "is not installed" not in last and "is installed" not in last
    assert "systemctl" not in old.calls() and old.other in old.keys.read_text()
    if fail == "down":  # first.py's own line, which the block's doesn't contradict
        assert "first install: v0.3.1 is installed here, but zab-files doesn't pass" in done.stderr
    # and the README's entry for that line claims no more: what serves is first.py's line's
    entry = WORDS[WORDS.index("then `stopped: the first install of v… stopped with exit …`**") :]
    entry = entry[: entry.index("- **`stopped: this host has the update helper's units")]
    still, other = entry.split("**After any other line, the new release may be in place, or on "
                               "its way,**")  # fmt: skip
    assert "**The release before still serves after these lines alone:**" in still
    assert "`rolled back: <check>`" in still and "but for another run's lock" in still
    for case in ("`another run of the helper holds its lock`", "`v… runs here, but not as its "
                 "helper installs it`", "`v… is installed here, but zab-files doesn't pass its "
                 "checks`", "`the selftest's key couldn't be tried on …` at a paste after the "
                 "install", "`internal error`", "`broken`"):  # fmt: skip
        assert case in other and case not in still, case
    assert "$RELEASE is not installed" not in WORDS and "… is not installed" not in WORDS


def test_a_paste_after_a_first_install_was_cut_goes_through_its_helper_again(old):
    """Killed after its switch: /opt/zab-files holds the helper, and its copy is still there.
    The next paste takes the first install's way again, where first.py recovers, never the way
    of a host that had the helper, whose own first run would roll the release back."""
    done = old.run(fail="killed")
    assert done.returncode == 1 and f"{STOPPED} 137: " in done.stdout
    assert (old.root / "opt/zab-files/workshop/adminserver/files-host/update.py").exists()
    assert "systemctl" not in old.calls() and old.other in old.keys.read_text()
    shutil.rmtree(*(old.root / MARK).glob("release.*"))  # cut as it took its copy: the mark alone
    again = old.run()
    assert again.returncode == 0, again.stdout + again.stderr
    assert ("ok: the values, and a first install before this one didn't end: v0.3.1 is "
            "installed first") in again.stdout  # fmt: skip
    assert "first install: v0.3.1 runs already" in again.stderr
    assert old.ran() == 2 and not (old.root / MARK).exists()


def test_no_gitattributes_of_the_release_changes_what_root_runs(tmp_path):
    """#1145: `git archive` honours a release's `.gitattributes`, so an
    `export-ignore` could leave GitHub's host keys out of the copy, and an `export-subst`
    rewrite a module before root runs it. The block turns every attribute off in its
    repository, with the helper's own line (`update.ATTRIBUTES`): the copy is the tag's files,
    byte for byte."""
    host = OldHost(tmp_path, attributes=GITATTRIBUTES)
    assert host.run(fail="refused").returncode == 1
    (copy,) = (host.root / MARK).glob("release.*")
    found = [p for rel in TAKEN for p in (host.public / rel, *(host.public / rel).rglob("*"))]
    taken = [p.relative_to(host.public) for p in found if p.is_file()]
    assert len(taken) > 8 and Path("workshop/adminserver/github-known-hosts") in taken
    for rel in taken:
        assert (copy / rel).read_bytes() == (host.public / rel).read_bytes(), rel
    assert b"$Format:%H$" in (copy / SUBST).read_bytes()
    (line,) = re.findall(r'^ATTRIBUTES = "(.*)\\n"$', (HELPER / "update.py").read_text(), re.M)
    assert f"echo '{line}' >" in BLOCK


@pytest.mark.parametrize("kind", [Host, OldHost])
def test_a_paste_beside_another_says_so_and_changes_nothing(tmp_path, kind):
    """#1145: the block takes a lock of its own before it looks at anything,
    and holds it to its end. A paste that finds it held stops there, on either kind of host."""
    host = kind(tmp_path)
    keys = host.keys.read_text()
    lock = host.root / "home/ubuntu/.ssh/zab-files-bootstrap.lock"  # in ubuntu's own ~/.ssh
    with lock.open("a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        done = host.run()
    assert done.returncode == 1 and done.stdout.count("\n") == 1, done.stdout + done.stderr
    assert done.stdout.startswith("stopped: another paste of this block is at work on this host")
    assert host.keys.read_text() == keys and not (host.root / "calls").exists()
    assert sorted(p.name for p in (host.root / "etc/zab-files").iterdir()) == []
    assert not (host.root / "var").exists() and list((host.root / "tmp").iterdir()) == []
    after = host.run()  # the lock went with its holder
    assert after.returncode == 0, after.stdout + after.stderr
    assert lock.stat().st_mode & 0o777 == 0o600  # which no other account can open, to hold it


def test_a_link_in_the_releases_helper_is_refused_before_anything_of_it_runs(tmp_path):
    """#1145: an archive keeps links, and tar extracts them. A
    link among the files root runs is signed as a link's text, and Python would follow it to a
    file of this host's. A copy must hold plain files and directories alone (deploy.sh's rule
    for its payload), or nothing of it runs: not as `ubuntu`, for the floor, before anything
    changes; and not as root."""
    host = OldHost(tmp_path, link="linked.py")
    done = host.run()
    said = "stopped: v0.3.1's first install can't be taken: "
    assert done.returncode == 1 and said in done.stdout, done.stdout + done.stderr
    assert "holds a link" in done.stdout and ": nothing was changed" in done.stdout
    host.unchanged()
    assert host.ran() == 0


def test_a_copy_that_cant_be_extracted_stops_the_block_naming_no_other_cause(old):
    """The tree holds first.py by then (asked before step 3), so a copy that can't be taken may
    be an archive or an extraction that failed (a full disk, say), whose own line says why:
    the block's line names that among its causes, with a link and a scan that failed. Nothing
    of the copy runs, and nothing changes."""
    done = old.run(fail="untar")
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == (
        "stopped: v0.3.1's first install can't be taken: its archive or its extraction failed, "
        "as the lines above say, or its helper holds a link or something else that is no file "
        "or directory, or couldn't be looked through: nothing was changed")  # fmt: skip
    assert "No space left on device" in done.stderr and old.ran() == 0
    old.unchanged()


def test_the_copy_root_runs_is_roots_and_read_by_all_whatever_the_umask(old):
    """What the helper's own staging guarantees of what it extracts (tarfile's `data` filter:
    no owner, no special bit, no write for others; its directories 0755 whatever the umask),
    the block's copy has too: under a umask of 077, zab-files-selftest still reads GitHub's
    host keys there, and nothing in it is writable by another, or setuid."""
    assert old.run(fail="refused", umask=0o077).returncode == 1
    (copy,) = (old.root / MARK).glob("release.*")
    modes = {p.stat().st_mode & 0o7777 for p in [copy, *copy.rglob("*")]}
    assert modes == {0o755, 0o644}, [oct(mode) for mode in modes]
    assert (old.root / MARK).stat().st_mode & 0o777 == 0o755


def test_a_key_that_cant_push_keeps_the_mark_of_a_release_already_switched(old):
    """#1145: first.py's exit 3 can come with the release in place
    already (a paste whose session was lost after the switch; the key gone from the scratch
    repository since). The mark stays: the next paste goes through first.py again, which
    asks the key again, never the way of a host that had the helper, which would end `ok`
    with a key that can't push."""
    assert old.run(fail="killed").returncode == 1  # switched, then its session was lost
    assert (old.root / "opt/zab-files/workshop/adminserver/files-host/update.py").exists()
    done = old.run(fail="nopush")
    assert done.returncode == 1 and "stopped: that key can't push to zab-scratch yet" in done.stdout
    assert (old.root / MARK).is_dir() and "systemctl" not in old.calls()  # no step after it
    again = old.run()
    assert again.returncode == 0, again.stdout + again.stderr
    assert old.ran() == 3 and not (old.root / MARK).exists()


@pytest.mark.parametrize(
    ("fail", "said"),
    [("find", "nothing was changed"), ("find-root", "nothing of it was run as root")],
)
def test_a_scan_of_the_copy_that_fails_stops_the_block_as_a_link_does(old, fail, said):
    """#1145: a scan is taken by its exit as well as its output. Read by its output alone, a
    `find` that failed before it printed anything would pass for a copy with nothing odd in
    it, and first.py would run from a copy nobody had looked through. Of either copy: the one
    `ubuntu` asks the floor of, before anything changes, and the one root runs."""
    done = old.run(fail=fail)
    assert done.returncode == 1 and f"couldn't be looked through: {said}" in done.stdout, (
        done.stdout + done.stderr)  # fmt: skip
    assert old.ran() == 0
    if fail == "find":
        old.unchanged()
    else:
        assert list((old.root / MARK).iterdir()) == []  # root's copy went


def test_a_fetch_that_takes_too_long_is_a_fetch_that_failed(old):
    """#1145: every git of the block runs within the helper's own
    deadline (`tagcheck.GIT_SECONDS`), so a connection that stays open without data never
    holds the block's lock for good; each curl has a deadline of its own."""
    done = old.run(fail="slow")
    said = "stopped: the fetch of v0.3.1 from"
    assert done.returncode == 1 and said in done.stdout, done.stdout + done.stderr
    assert "failed, or took over 300 s" in done.stdout
    old.unchanged()
    (seconds,) = re.findall(
        r"^GIT_SECONDS = (\d+)$", (ROOT / "src/zab/admin/tagcheck.py").read_text(), re.M
    )
    assert f"timeout -k 10 {seconds} env -i " in BLOCK and BLOCK.count("/usr/bin/git ") == 1
    assert all("--max-time" in line for line in BLOCK.splitlines() if "curl " in line)


def test_the_deadline_keeps_ctrl_c_and_never_the_lock(old):
    """`timeout` runs git in a process group of its own, which is how the time's end takes
    git-remote-https with git; the terminal's Ctrl-C doesn't reach that group. Waited for as a
    foreground command, a fetch that hangs would run on to its deadline, and the block would
    then go on, the interrupt dropped. The block waits for it with `wait`: the interrupt ends
    it at once, with nothing changed. And no git of the block's holds the descriptor of its
    lock, which one left behind would keep from every later paste."""
    done = old.run(fail="interrupt")
    assert done.returncode in (130, -signal.SIGINT), (done.returncode, done.stdout, done.stderr)
    assert "stopped" not in done.stdout and "ok: zab-files-selftest" not in done.stdout
    old.unchanged()
    assert old.run(fail="refused").returncode == 1 and old.ran() == 1  # every git of the block
    assert "fd 9 is open" not in old.calls(), old.calls()  # none with the lock's descriptor


ASKED = [
    "first-install", "files-host/update.py", "selftest/id_ed25519", "system/zab-files.service",
    "caddy/Caddyfile", "Caddyfile.before-bootstrap",
]  # fmt: skip


@pytest.mark.parametrize("word", ASKED)
def test_a_question_sudo_fails_to_answer_stops_the_block_and_is_no_answer(host, word):
    """#1145: a sudo that fails is no answer. Read as "no mark", a cut first install would go
    the way of a host that had the helper; read as "a mark", a host that has the helper, and
    keeps what it runs, would get RELEASE. Every
    question the block asks root is told by its answer, and a sudo that gives none stops the
    block: the mark, the helper's files, the selftest's key (never made again), the unit and
    the Caddyfile (no restart of what is as the release has it), the Caddyfile's first
    backup (never written over)."""
    assert host.run().returncode == 0  # bootstrapped: every step is done already
    backup = host.root / "etc/caddy/Caddyfile.before-bootstrap"
    if "before" in word:  # the Caddyfile changed since: its first backup is asked for again
        host.caddyfile.write_text(host.caddyfile.read_text() + "# changed since\n")
    held = [host.keys, backup, host.caddyfile, host.root / "etc/systemd/system/zab-files.service",
            host.root / "etc/zab-files/selftest/id_ed25519"]  # fmt: skip
    before, calls = [path.read_bytes() for path in held], host.calls()
    done = host.run(fail=f"deaf={word}")
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1 and last.startswith("stopped: no answer to `"), (
        done.stdout + done.stderr)  # fmt: skip
    assert word in last and [path.read_bytes() for path in held] == before
    since = host.calls()[len(calls) :]
    assert "restart" not in since and "first.py" not in since, since  # nothing on a guess
    again = host.run()
    assert again.returncode == 0 and "has the helper" in again.stdout, again.stdout + again.stderr
    assert held[1].read_bytes() == before[1] and held[4].read_bytes() == before[4]


def test_a_mark_sudo_cant_answer_for_keeps_a_cut_installs_recovery(old):
    """The same, where a first install was cut after its switch, which leaves its mark, and
    the helper in place: a sudo that can't say whether the mark is there stops the block, and
    the next paste goes through first.py again, never the way of a host that had the helper,
    whose first run would roll the release back."""
    assert old.run(fail="killed").returncode == 1
    done = old.run(fail="deaf=first-install")
    assert done.returncode == 1 and done.stdout.startswith("stopped: no answer to `")
    assert old.ran() == 1 and (old.root / MARK).is_dir() and "systemctl" not in old.calls()
    again = old.run()
    first = "ok: the values, and a first install before this one didn't end: v0.3.1 is installed"
    assert again.returncode == 0 and again.stdout.startswith(first), again.stdout + again.stderr
    assert old.ran() == 2 and "first install: v0.3.1 runs already" in again.stderr


def test_an_authorized_keys_that_cant_be_counted_is_left_with_its_first_backup(host):
    """The same pattern at step 8: a count that failed, read as "not one line", would have a
    paste after the first write the first run's backup of authorized_keys over. GNU grep
    prints `0` for a file it can't read, and exits 2: the count is taken by grep's exit alone
    (#1145)."""
    assert host.run().returncode == 0
    backup = host.keys.with_name("authorized_keys.before-bootstrap")
    kept = backup.read_text()
    done = host.run(fail="nocount")
    assert done.returncode == 1 and "authorized_keys can't be read" in done.stdout, done.stdout
    assert backup.read_text() == kept and host.other in kept
    assert host.keys.read_text() == host.dedicated + "\n"


@pytest.mark.parametrize("left", ["between its renames", "a release without the helper"])
def test_a_bootstrapped_host_without_its_helper_just_now_gets_no_first_install(old, left):
    """#1145: an in-band update moves /opt/zab-files to .old, then .new into place, and this
    block's lock doesn't keep the helper out. Cut there, or caught there, the host has none of
    the helper's files. Taken for a host without the helper, it would get a mark, then
    first.py, which would put the old release back and go on to RELEASE, on a host that keeps
    what it runs. The helper's own units, which step 5 alone installs,
    say what the host is: with them and no mark, a helper that is missing is a stop."""
    assert old.run().returncode == 0 and old.ran() == 1  # installed, and bootstrapped
    opt = old.root / "opt"
    shutil.rmtree(opt / "zab-files.old")
    (opt / "zab-files").rename(opt / "zab-files.old")
    if left == "between its renames":
        (opt / "zab-files.new").mkdir()
    else:  # put back by hand, to a release before the helper
        (opt / "zab-files/workshop/files").mkdir(parents=True)
    held = sorted(str(path) for path in old.root.rglob("*") if path.name != "calls")
    calls = old.calls()
    done = old.run()
    said = "stopped: this host has the update helper's units already, and /opt/zab-files holds"
    assert done.returncode == 1 and done.stdout.startswith(said), done.stdout + done.stderr
    assert done.stdout.count("\n") == 1 and "sudo systemctl start zab-files-update" in done.stdout
    assert old.ran() == 1 and not (old.root / MARK).exists()
    assert sorted(str(path) for path in old.root.rglob("*") if path.name != "calls") == held
    assert "systemctl" not in old.calls()[len(calls) :]
    # the helper's next run puts it back; the paste after it is a host that has the helper
    if left == "between its renames":
        (opt / "zab-files.new").rmdir()
    else:
        shutil.rmtree(opt / "zab-files")
    (opt / "zab-files.old").rename(opt / "zab-files")
    again = old.run()
    assert again.returncode == 0 and "has the helper" in again.stdout and old.ran() == 1


def test_whether_the_helpers_units_are_there_is_a_question_too(old):
    """A sudo that can't say whether the helper's units are installed is no "never
    bootstrapped": the block stops, before a first install."""
    done = old.run(fail="deaf=system/zab-files-update.service")
    assert done.returncode == 1 and done.stdout.startswith("stopped: no answer to `test -e ")
    old.unchanged()
    assert old.ran() == 0


def test_a_comparison_that_fails_is_no_answer(host):
    """`asked` takes the command's own exit, 0 or 1: a cmp that couldn't compare (2) was
    "differs", and Caddy got a file and a restart on a guess."""
    assert host.run().returncode == 0
    backup = host.root / "etc/caddy/Caddyfile.before-bootstrap"
    kept, calls = backup.read_bytes(), host.calls()
    host.caddyfile.unlink()  # nothing to compare the release's with
    done = host.run()
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1 and last.startswith("stopped: no answer to `cmp -s "), done.stdout
    assert "restart" not in host.calls()[len(calls) :] and backup.read_bytes() == kept
    assert not host.caddyfile.exists()


#: A command that fails once it has printed what would pass for its answer (`fail`), on a host
#: of that kind, and where the block must then stop: never go on with the value.
PRINTED = [
    ("allowed-fp", Host, "stopped: ALLOWED is not SECURITY.md's line"),
    ("keep-count", Host, "authorized_keys holds the dedicated key 1 times, not once, or its"),
    ("getent-fails", Host, "stopped: getent can't say whether zab-files-selftest exists"),
    ("state-fails", Host, "stopped: a run of zab-files-update.service is still under way"),
    ("last-fp", Host, "authorized_keys: not the dedicated key alone"),
    ("venv-fails", OldHost, "stopped: python3-venv isn't installed, though apt-get ended well"),
    ("type-fails", OldHost, "stopped: v0.3.1: a lightweight tag"),
    ("list-fails", OldHost, "stopped: v0.3.1: its files can't be listed"),
    ("version-count", OldHost, "stopped: v0.3.1: its pyproject.toml has another version"),
]


@pytest.mark.parametrize(("fail", "kind", "said"), PRINTED)
def test_a_command_that_fails_with_its_answer_printed_stops_the_block(tmp_path, fail, kind, said):
    """#1145, the whole family: a value read out of a command substitution whose command
    failed (`[ "$(…)" = … ]` asks the output alone) passes a failure for an answer. A
    fingerprint, a count, a status, a type: each is an assignment of its own, taken only if
    its command ended well."""
    host = kind(tmp_path)
    done = host.run(fail=fail)
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1 and said in last, done.stdout + done.stderr
    if kind is OldHost:
        host.unchanged()


def test_a_request_url_cut_after_its_status_line_is_no_404(host):
    """The same, where the value is a warning's: curl that fails with `404` printed (the
    status line read, then nothing in time) said "no request served now"."""
    done = host.run(fail="request-cut")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "answers 000, not 404" in done.stdout and "answers 404:" not in done.stdout


def test_a_host_with_nothing_in_opt_zab_files_gets_no_first_install(old):
    """The same misreading on a host this block never bootstrapped: an update by hand moves
    /opt/zab-files to .old before .new takes its place (README, step 6). With no directory
    there, and no mark, the host is no "host without the helper": nothing runs for a first
    install to take on, and the block stops."""
    opt = old.root / "opt"
    (opt / "zab-files").rename(opt / "zab-files.old")
    done = old.run()
    said = "stopped: /opt/zab-files is no directory, and no first install began here"
    assert done.returncode == 1 and done.stdout.startswith(said), done.stdout + done.stderr
    assert old.ran() == 0 and not (old.root / "var").exists()
    assert sorted(path.name for path in (old.root / "etc/zab-files").iterdir()) == []
    (opt / "zab-files.old").rename(opt / "zab-files")
    old.unchanged()


def test_no_value_of_the_block_is_read_from_inside_a_test():
    """The family's form, kept out for good: `[ "$(…)" = … ]`, `[[ $(…) == … ]]` and `case $(…)`
    ask a command's output and never its exit. Every command substitution of the block is an
    assignment, whose failure the line itself answers (`&&`, `||`), or `set -e` does; the one
    other is the text of a stop."""
    around = re.findall(r"(.)\$\((?!\()(\w+)", BLOCK)
    assert sorted(set(a + b for a, b in around if a != "=")) == [" printf"], around
    (message,) = [line for line in BLOCK.splitlines() if ": $(printf" in line]
    assert message.lstrip().startswith("stop \"the new Caddyfile doesn't validate: ")
    assert len(around) > 20 and "grep -c" in BLOCK
    for line in BLOCK.splitlines():  # a count is taken by grep's own exit, on its own line
        if "grep -c" in line:
            assert re.search(r"^ +[A-Z]+=\$\(.*grep -c.*\) (&&|\|\|) ", line), line


@pytest.mark.parametrize("fail", ["otherwise", "four"])
def test_a_release_first_py_didnt_install_keeps_the_mark_at_every_paste(old, fail):
    """#1145: first.py has no exit for "that release is here, installed by hand". With one, at
    which the block took its mark away, a REVISION of another commit and the helper's files
    there would have the next paste skip the tag's verification and install that checkout's
    units as root. first.py installs a release or refuses, the block keeps the mark at every
    refusal, and the paste after goes to first.py again, never on to steps 5 to 8."""
    assert old.run(fail="refused").returncode == 1 and (old.root / MARK).is_dir()
    # a checkout of that version put in place by hand since, the helper's files with it
    by_hand = old.root / "opt/zab-files/workshop/adminserver"
    shutil.copytree(old.public / "workshop/adminserver", by_hand)
    for pastes in (2, 3):
        done = old.run(fail=fail)
        said = f"{STOPPED} {4 if fail == 'four' else 1}: first.py's own line above"
        assert done.returncode == 1 and said in done.stdout, done.stdout + done.stderr
        assert (old.root / MARK).is_dir() and old.ran() == pastes
        assert "systemctl" not in old.calls() and old.other in old.keys.read_text()
    assert 'if [ "$RC" = 3 ]' in BLOCK and BLOCK.count('"$RC" = ') == 2  # 3 and 0, no other


#: The README's move of the helper's state aside, under its lock, all but the lock and
#: `taken.jsonl`, which never leave (*Rollback*'s recipe and *After an update by hand*: one
#: command; #1159's Codex reviews 3 and 4: a command cut midway is run again).
MOVE = (
    "sudo flock -n /var/lib/zab-files-update/lock sh -c 'S=/var/lib/zab-files-update; "
    'ASIDE=$S.aside-$(date -u +%Y%m%dT%H%M%SZ); mkdir -p -m 0700 "$ASIDE" && find "$S" '
    '-mindepth 1 -maxdepth 1 ! -name lock ! -name taken.jsonl -exec mv -t "$ASIDE" -- {} +\' &&'
)


def kept(state: Path, ledger: bytes, inode: int) -> None:
    """The state directory after MOVE: its lock and `taken.jsonl` alone, the ledger the same
    file, never moved (its inode), with its bytes and mode; the directory root's 0711."""
    assert sorted(p.name for p in state.iterdir()) == ["lock", "taken.jsonl"]
    found = (state / "taken.jsonl").stat()
    assert (state / "taken.jsonl").read_bytes() == ledger and found.st_ino == inode
    assert stat.S_IMODE(found.st_mode) == 0o600 and stat.S_IMODE(state.stat().st_mode) == 0o711


def taken(state: Path) -> bytes:
    """A record of one request taken, in `state`, as the helper's `take` writes it (0600)."""
    line = b'{"ts": "2026-11-29T00:00:00Z", "plan": "p", "nonce": "' + b"n" * 32 + b'"}\n'
    fd = os.open(state / "taken.jsonl", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(line)
    return line


def run_readme(block: str, root: Path, *paths: str) -> subprocess.CompletedProcess:
    """A block of the README's, run with bash on `root`: each of `paths` under it, sudo as
    the command itself, systemctl as nothing."""
    for path in paths:
        block = block.replace(path, f"{root}{path}")
    body = 'sudo() { "$@"; }\nsystemctl() { :; }\n' + block
    return subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                          check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip


def test_a_rollback_by_hand_after_a_first_install_is_bootstrapped_again_as_said(old):
    """#1149, item 1: after a first install, `/opt/zab-files.old` is a release without the
    helper. Rolled back to it by hand (*Rollback*), the host has the helper's units and no
    helper: the timer would fail every minute, and the block refuses the host. The README's
    question tells that release apart, and its recipe (the units removed, the state moved aside
    under the helper's own lock) makes the host one without the helper, which the block
    first-installs again. (The refusal before the recipe is
    test_a_bootstrapped_host_without_its_helper_just_now_gets_no_first_install's.) Two pastes,
    each a few seconds for its tag's fetch and verification: the recipe's outcome is the
    second's first install, which no smaller run shows."""
    assert old.run().returncode == 0 and old.ran() == 1  # first-installed, then bootstrapped
    opt = old.root / "opt"
    part = README[README.index("**After a first install** (the bootstrap's") :
                  README.index("**If a chain stopped between its two renames,**")]  # fmt: skip
    asked, recipe = re.findall(r"^```bash\n(.*?)^```$", part, re.S | re.M)
    assert run_readme(asked, old.root, "/opt").stdout == "it has the helper\n"  # before, no
    (opt / "zab-files").rename(opt / "zab-files.failed")  # *Rollback*'s renames
    (opt / "zab-files.old").rename(opt / "zab-files")
    # asked of the release put back, after the rollback (#1159's Codex review), by root, whose
    # own answer it is: a sudo that fails says neither
    assert run_readme(asked, old.root, "/opt").stdout == "no helper\n"
    failed = "sudo() { echo 'sudo: a password is required' >&2; return 1; }\n" + asked
    assert run_readme(failed, old.root, "/opt").stdout == ""
    # the helper as the block counts it, every file of its list (#1159's second Codex review):
    # a release with update.py alone, as one commit shipped it, has no helper
    files = re.search(r"^  for f in (.*); do$", BLOCK, re.M)
    assert files and f"for f in {files[1]}; do test -f " in asked
    alone = opt / "zab-files/workshop/adminserver/files-host"
    alone.mkdir(parents=True)
    (alone / "update.py").write_text("")
    assert run_readme(asked, old.root, "/opt").stdout == "no helper\n"
    shutil.rmtree(opt / "zab-files/workshop/adminserver")
    # the helper's record of the requests it took stays, as it was (#1159's third Codex review):
    # with it, a request a killed apply left served is never taken twice
    state = old.root / "var/lib/zab-files-update"
    ledger = taken(state)
    inode = (state / "taken.jsonl").stat().st_ino
    assert MOVE in recipe
    # the helper's lock held: `flock -n` prints nothing, and the recipe's own line says what
    # no line means (#1159's review, N2)
    fd = os.open(state / "lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        held = run_readme(recipe, old.root, "/etc/systemd/system", "/var/lib/zab-files-update")
    finally:
        os.close(fd)
    said = "stopped: the line above says which step failed; no line: a run of the helper holds"
    assert (held.stdout, held.stderr) == (said + " its lock\n", "")
    done = run_readme(recipe, old.root, "/etc/systemd/system", "/var/lib/zab-files-update")
    assert done.stdout == "a host without the helper\n", done.stdout + done.stderr
    kept(state, ledger, inode)
    again = old.run()
    first = "ok: the values, and the running release has no update helper: v0.3.1 is installed"
    assert again.returncode == 0 and again.stdout.startswith(first), again.stdout + again.stderr
    assert old.ran() == 2 and list(old.root.glob("var/lib/zab-files-update.aside-*"))
    assert (state / "taken.jsonl").read_bytes() == ledger  # and the bootstrap keeps it


def test_the_helpers_state_moved_aside_after_an_update_by_hand_is_the_bootstrap_as_it_was(old):
    """What a maintainer does who updated by hand after a first install that failed (README,
    *After an update by hand*): his own act, by one command, which moves the helper's state
    aside. The host is then one that has the helper and no state, the bootstrap's case before
    #1139: the mark is gone with the rest, first.py isn't run, and the helper's first run
    says `ready`, where the status left by the failed attempt said `refused`. All but the
    lock and the record of the requests the helper took, `taken.jsonl`, which never leave,
    so that it never acts twice on one, even after a command cut midway and run again
    (#1159's Codex reviews 3 and 4)."""
    assert old.run(fail="refused").returncode == 1 and (old.root / MARK).is_dir()
    state = old.root / "var/lib/zab-files-update"
    (state / "status").mkdir()
    (state / "status/status.json").write_text('{"version": 1, "plan": "", "phase": "refused"}\n')
    (state / "switch-pending").write_text('{"version": 1, "step": "renames"}')
    ledger = taken(state)
    inode = (state / "taken.jsonl").stat().st_ino
    by_hand = old.root / "opt/zab-files/workshop/adminserver"
    shutil.copytree(old.public / "workshop/adminserver", by_hand)
    assert README.count(MOVE) == 2 and "**After an update by hand.**" in README
    move = MOVE.removesuffix(" &&")
    done = run_readme(move, old.root, "/var/lib/zab-files-update")
    assert done.returncode == 0, done.stderr  # that command, on this root
    kept(state, ledger, inode)
    # a command cut midway, which left an entry behind: run again, it moves the rest, and the
    # ledger never left (#1159's fourth Codex review)
    (state / "work").mkdir()
    done = run_readme(move, old.root, "/var/lib/zab-files-update")
    assert done.returncode == 0, done.stderr
    kept(state, ledger, inode)
    asides = list(state.parent.glob("zab-files-update.aside-*"))  # one, or two a second apart
    (aside,) = [a for a in asides if (a / "first-install").is_dir()]
    assert sum((a / "work").is_dir() for a in asides) == 1
    done = old.run()
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("ok: the values, and the running release has the helper\n")
    assert old.ran() == 1 and not (old.root / MARK).exists()
    assert '"phase": "ready"' in (state / "status/status.json").read_text()
    assert (aside / "switch-pending").exists() and (aside / "first-install").is_dir()


def test_an_update_by_hand_begins_with_the_helpers_lock_free(tmp_path):
    """The update by hand after a first install that failed takes the helper's lock only at
    its end, to move the state aside, and an install whose session was lost goes on for
    minutes. So its first act is a check of that lock, by the helper's own path, before
    anything is staged or moved: free, `no install at work`; held, `stopped:`. "Failed" is
    said exactly, and the two lines of an install still at work are named as not it. The
    move's `stopped:` is told apart by root's own answer, `there` or `none`, which a sudo that
    fails gives neither of."""
    after = README[README.index("**After an update by hand.**") :
                   README.index("**Why before any paste.**")]  # fmt: skip
    state = re.search(r'def state\(self\) -> str:.*?return f"\{self\.prefix\}([^"]+)"',
                      (HELPER / "host.py").read_text(), re.S)[1]  # fmt: skip
    assert 'f"{paths.state}/lock"' in (HELPER / "update.py").read_text()  # update.locked's
    lock = f"{state}/lock"
    check, ledger, move, asked = re.findall(r"^```bash\n(.*?)^```$", after, re.S | re.M)
    assert check.startswith(f'sudo flock -n {lock} true && echo "no install at work" || echo ')
    assert move.startswith(f"sudo flock -n {lock} sh -c 'S={state}; ") and MOVE in move
    # whether a request could be replayed, root's answer, before the state's move: the 404 of
    # step 8's first block asked only at `requests taken`, so that a host whose helper took
    # none recovers with the admin server offline (#1159's Codex round 8, 9.2)
    assert 'f"{paths.state}/taken.jsonl"' in (HELPER / "update.py").read_text()  # take's
    assert ledger == (f"sudo sh -c 'if test -s {state}/taken.jsonl; then echo \"requests taken\"; "
                      "else echo \"none taken\"; fi'\n")  # fmt: skip
    ours = tmp_path / "ledger-state"
    ours.mkdir()
    for record, sudo, said in (
        (None, '"$@"', "none taken\n"), (b"", '"$@"', "none taken\n"),
        (b'{"plan": "p", "nonce": "n"}\n', '"$@"', "requests taken\n"),
        (None, "echo 'sudo: a password is required' >&2; return 1", ""),
    ):  # fmt: skip
        (ours / "taken.jsonl").unlink(missing_ok=True)
        if record is not None:
            (ours / "taken.jsonl").write_bytes(record)
        body = f"sudo() {{ {sudo}; }}\n" + ledger.replace(state, str(ours))
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        assert done.stdout == said, (record, sudo, done.stdout, done.stderr)
    words = " ".join(after.split())
    assert words.index("**First, before anything else:**") < words.index("**Then, in this order")
    for said in ("**Failed** means exactly this", "is neither `another run of the helper holds "
                 "its lock`, nor one that ends `nothing was started`, nor one of a unit that may "
                 "have run (`systemd-run: …`, `its unit ended otherwise …`, `systemd-run ended "
                 "…`, `its unit's record can't be read …`, `interrupted: …`)", "`another paste "
                 "of this block is at work` or `a first install is at work`, are an install or a "
                 "paste at work",
                 "- `none`: there is no state to move. Paste the block.",
                 "- neither (sudo's own line): nothing was asked."):  # fmt: skip
        assert said in words, said
    assert "|| echo none" not in after  # never `none` for a sudo that failed
    mine = tmp_path / "lock"
    body = 'sudo() { "$@"; }\n' + check.replace(lock, str(mine))

    def run() -> str:
        return subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"}).stdout  # fmt: skip

    assert run() == "no install at work\n"
    with mine.open("a") as install:
        fcntl.flock(install, fcntl.LOCK_EX)
        assert run() == "stopped: the helper's lock is held, or can't be taken\n"
    assert asked == f"sudo sh -c 'if test -d {state}; then echo there; else echo none; fi'\n"
    for sudo, there, said in (
        ('"$@"', True, "there\n"),
        ('"$@"', False, "none\n"),
        ("echo 'sudo: a password is required' >&2; return 1", True, ""),
    ):
        where = tmp_path / ("state" if there else "none-here")
        if there:
            where.mkdir(exist_ok=True)
        body = f"sudo() {{ {sudo}; }}\n" + asked.replace(state, str(where))
        done = subprocess.run(["/bin/bash", "-c", body], capture_output=True, text=True,  # noqa: S603
                              check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
        assert done.stdout == said, (sudo, there, done.stdout, done.stderr)


UTF8 = "en_US.UTF-8"  # a login's locale, where bash's [a-z] takes é, and [0-9] takes ²


def bash_takes_more_than_ascii(locale: str) -> bool:
    """Whether bash's bracket ranges take a letter and a digit that are no ASCII ones, under
    `locale` (installed here, and not C's)."""
    done = subprocess.run(["/bin/bash", "-c", "[[ é =~ ^[a-z]$ && ² =~ ^[0-9]$ ]]"],
                          env={"PATH": "/usr/bin:/bin", "LC_ALL": locale},
                          capture_output=True, check=False)  # fmt: skip
    return done.returncode == 0


#: Each value whose pattern has a class, with one letter that is no ASCII one where its class
#: takes letters, and one such digit where it takes digits.
NOT_ASCII = [
    ("FILES_HOST", "filés.example.org"), ("FILES_HOST", "files².example.org"),
    ("SCRATCH", "scrätch"), ("SCRATCH", "scratch²"),
    ("RELEASE", "v0.3.1²"),
    ("REQUEST_URL", "https://admin.exämple.org/_zab/files-host/request.json"),
    ("REQUEST_URL", "https://admin.example.org/_zab/files-host/request².json"),
    ("PUBLIC_REPO", "https://github.com/Exämple/zab.git"),
    ("PUBLIC_REPO", "https://github.com/Example/zab².git"),
    ("DEDICATED_FP", "é"), ("DEDICATED_FP", "²"),  # in the last of the fingerprint's 43
    ("ALLOWED", "é"), ("ALLOWED", "²"),  # in the principal
]  # fmt: skip


@pytest.mark.parametrize(("name", "value"), NOT_ASCII)
def test_the_values_take_ascii_letters_and_digits_alone_whatever_the_logins_locale(
    host, name, value
):
    """A client's ssh forwards its locale (`SendEnv LANG LC_*`), and where the host has it,
    bash's `[a-z]` takes `é` and `[0-9]` takes `²`: a host name of such letters would pass to
    update.toml, which the helper's own patterns refuse. The block's subshell sets `LC_ALL=C`
    first, so each pattern takes what it says, under any locale."""
    if not bash_takes_more_than_ascii(UTF8):
        pytest.skip(f"no {UTF8} here whose bracket ranges take more than ASCII")
    if name == "DEDICATED_FP":
        value = host.fp[:-1] + value
    elif name == "ALLOWED":
        value = ALLOWED_LINE.replace("drew@", f"dr{value}w@", 1)
        assert value != ALLOWED_LINE
    done = host.run(locale=UTF8, **{name: f"'{value}'"})
    said = ("stopped: ALLOWED is not one signer's line" if name == "ALLOWED"
            else f"stopped: {name}='{value}'")  # fmt: skip
    assert done.returncode == 1 and done.stdout.startswith(said), done.stdout + done.stderr
    assert done.stdout.count("\n") == 1 and host.calls() == ""
    assert sorted(p.name for p in (host.root / "etc/zab-files").iterdir()) == []


def flat(text: str) -> str:
    """A command over several lines, as one: its continuations joined, its spaces single."""
    return " ".join(text.replace("\\\n", " ").split())


def test_the_blocks_fetch_is_the_helpers_own_setting_by_setting():
    """#1139's criterion 1: the tag is fetched anonymously, with no credential helper, no
    prompt and no redirect, and each object checked, as the helper fetches one (update.fetch,
    update.repository). No offline run tells one of these settings from its absence: the
    tests fetch over git's file transport, from a path, with no configuration that a reset
    would drop (`env -i`, no system or global file), no replace ref, no HTTP and so no
    redirect, credential or prompt, and `fetch.fsckObjects` and `transfer.fsckObjects` each
    do the other's work. So the block's fetch and its git's environment are held to the
    helper's own, setting by setting."""
    source = (HELPER / "update.py").read_text()
    fetch = source[source.index("\ndef fetch(") : source.index("\ndef stage(")]
    settings = [s.replace("{protocol}", "$VIA") for s in re.findall(r'"-c", f?"([^"]+)"', fetch)]
    assert len(settings) == 7 and {"credential.helper=", "http.followRedirects=false",
        "protocol.allow=never", "fetch.fsckObjects=true", "transfer.fsckObjects=true"} <= set(
        settings)  # fmt: skip
    command = flat(BLOCK[BLOCK.index("    g -c fetch.") : BLOCK.index('stop "the fetch of ')])
    for setting in settings:
        assert f" -c {setting} " in command or f' -c "{setting}" ' in command, setting
    (flags,) = re.findall(r"flags = \[([^\]]*)\]", fetch)
    assert f" fetch {' '.join(re.findall(r'"([^"]+)"', flags))} " in command
    repository = source[source.index("\ndef repository(") : source.index("\ndef fetch(")]
    env = re.findall(r'"(\w+)": "([^"]*)"', repository)  # its plain values
    assert len(env) == 7 and ("GIT_TERMINAL_PROMPT", "0") in env
    assert ("GIT_NO_REPLACE_OBJECTS", "1") in env
    start = BLOCK.index("    g() {\n")
    git = flat(BLOCK[start : BLOCK.index("\n    }\n", start)])
    assert " env -i " in git and ' HOME="$W/home" TMPDIR="$W/temp" ' in git
    for key, value in [*env, ("GIT_CONFIG_GLOBAL", "/dev/null")]:  # os.devnull, the helper's
        assert f" {key}={value} " in git, key


def test_root_extracts_the_copy_with_neither_the_archives_owners_nor_its_modes():
    """Root's GNU tar keeps an archive's owners and modes unless told not to: the block's says
    `--no-same-owner --no-same-permissions`, as the helper's staging has tarfile's data filter
    take neither. No offline run tells either flag from its absence: the tests run tar as their
    own user, for whom both are tar's defaults; and as root neither would change what is seen
    after, git archive writing owner 0 and modes under `tar.umask=0022`, which the block's
    `chmod -R` sets again. So the block's command holds both."""
    (flags,) = re.findall(r"\btar -x ((?:--[\w-]+ )+)-C ", BLOCK)
    assert flags.split() == ["--no-same-owner", "--no-same-permissions"]
    assert BLOCK.count("-c tar.umask=0022 archive --format=tar ") == 1


@pytest.mark.parametrize("fail", ["verify-fails", "verify-unnamed"])
def test_a_signature_holds_by_verify_tags_exit_and_its_words_both(tmp_path, fail):
    """As tagcheck.verify takes one: verify-tag's exit 0, and its `Good "git" signature for
    <principal>`. The git here agrees with itself on every tag a test can make (a key no
    principal matches: `… signature with …`, `No principal matched.`, and exit 1), so each
    half alone is held by a verify-tag that says the other: its good line, then exit 1; exit
    0, with no principal named. Either is a refusal, before anything changes."""
    host = OldHost(tmp_path)
    done = host.run(fail=fail)
    last = done.stdout.splitlines()[-1]
    assert done.returncode == 1 and last == "stopped: v0.3.1: not signed by ALLOWED's key", (
        done.stdout + done.stderr)  # fmt: skip
    host.unchanged()
    assert host.ran() == 0


(ALLOWED_LINE,) = re.findall(r"^ALLOWED='(.*)'$", BLOCK, re.M)  # SECURITY.md's, as the block has it
ANOTHER = f'another@example.org namespaces="git" {OTHER_KEY}'  # a second signer's line
NOT_ONE_LINE = [
    f"$'{ALLOWED_LINE}\\n{ANOTHER}'",  # which the fingerprint of the first alone used to pass
    f"$'{ALLOWED_LINE}\\r'",
    f"$'{ANOTHER}\\n{ALLOWED_LINE}'",
    f"'{ALLOWED_LINE} {OTHER_KEY}'",
    f"'{ALLOWED_LINE.split()[0]} {' '.join(ALLOWED_LINE.split()[2:])}'",  # no namespaces
]


@pytest.mark.parametrize("value", NOT_ONE_LINE)
def test_allowed_is_one_signers_line_and_no_more(host, value):
    """#1145: ssh-keygen reads the first key of a value of several signers' lines and skips
    the rest. A block that fingerprinted what follows the first `namespaces="git"` of ALLOWED,
    and wrote the whole value to allowed_signers, would pass such a value, and name a second
    signer, whose tag a first install would take and run as root. ALLOWED is one signer's
    line, whole; what is fingerprinted is what is written."""
    done = host.run(ALLOWED=value)
    assert done.returncode == 1 and done.stdout.count("\n") == 1, done.stdout + done.stderr
    assert done.stdout.startswith("stopped: ALLOWED is not one signer's line, and no more: ")
    assert not (host.root / "etc/zab-files/allowed_signers").exists() and host.calls() == ""


def test_what_allowed_signers_holds_is_the_one_line_that_was_fingerprinted(host):
    """The same finding's other half: the two files that name the signer, the host's and the
    one the tag is verified with, get the matched line, never the value as it was given."""
    assert host.run().returncode == 0
    assert (host.root / "etc/zab-files/allowed_signers").read_text() == ALLOWED_LINE + "\n"
    assert BLOCK.count('"$ALLOWED"') == 0 and BLOCK.count("printf '%s\\n' \"$SIGNERS\"") == 2


VALUES = ["FILES_HOST", "SCRATCH", "REQUEST_URL", "DEDICATED_FP", "RELEASE_KIND", "RELEASE",
          "PUBLIC_REPO"]  # fmt: skip


@pytest.mark.parametrize("name", VALUES)
def test_no_value_of_the_blocks_takes_a_second_line(host, name):
    """The same question of the block's other values: each is held to a pattern, anchored at
    both ends, of characters that a newline isn't one of, before it reaches a file or a
    command. A value that is right but for a second line stops the block at that value, with
    nothing changed. The test pins what each pattern holds already."""
    given = {"FILES_HOST": "files.example.org", "SCRATCH": "zab-scratch", "RELEASE": "v0.3.1",
             "REQUEST_URL": "https://admin.example.org/_zab/files-host/request.json",
             "DEDICATED_FP": host.fp, "RELEASE_KIND": "final",
             "PUBLIC_REPO": "https://github.com/Example/zab.git"}  # fmt: skip
    done = host.run(**{name: f"$'{given[name]}\\nx'"})
    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stdout.startswith(f"stopped: {name}='{given[name]}\nx'"), done.stdout
    assert sorted(p.name for p in (host.root / "etc/zab-files").iterdir()) == []
    assert host.calls() == "" and host.other in host.keys.read_text()


def test_a_release_with_no_first_install_is_refused_before_anything_changes(tmp_path):
    """#1145: a release that verifies and has the update helper but no first.py, as the
    releases before 0.2.24, and as an admin server not yet upgraded names by `!version`.
    Asked only after steps 3 and 4, it would leave the selftest's account and key, the
    configuration and a mark, then fail, at every paste. The verified tag is asked for its
    first.py before anything changes."""
    host = OldHost(tmp_path, lacks="first.py")
    done = host.run()
    said = ("stopped: v0.3.1 has no first install (workshop/adminserver/files-host/first.py): the "
            "admin server must first run a release that has one")  # fmt: skip
    assert done.returncode == 1 and said in done.stdout, done.stdout + done.stderr
    host.unchanged()
    assert host.ran() == 0


#: The line step 1 stops with while a first install's unit is at work (#1148).
AT_WORK = (
    "stopped: a first install is at work on this host, in zab-files-first-install.service "
    "({}, {}), and this paste changed nothing: follow it (sudo journalctl -u "
    "zab-files-first-install -f -o cat), then paste again once it has ended\n"
)


def test_a_session_lost_while_the_install_runs_ends_the_block_and_not_the_install(old):
    """#1148. first.py runs the install in a unit of its own, which systemd starts outside the
    session: a session lost then hangs up the block's shell, which runs its EXIT trap and
    ends, and first.py's relay, and nothing after first.py's line runs. The trap takes the
    block's temporary directory alone: the unit goes on with its copy, under the mark.

    A paste while that unit is at work is past the block's own lock, which nothing of the lost
    session holds any more, and stops at step 1, by the unit's state: before steps 3 and 4,
    so that no file is rewritten under the install, and with nothing changed. The paste after
    its end goes through first.py again."""
    done = old.run(fail="lost")
    assert done.returncode in (129, -signal.SIGHUP), (done.returncode, done.stdout, done.stderr)
    assert "stopped" not in done.stdout and "ok: v0.3.1 runs" not in done.stdout
    assert list((old.root / "tmp").iterdir()) == []  # the trap's: the fetched tag's repository
    went, ended = old.root / "went-on", old.root / "install-ended"
    for _ in range(100):
        if went.exists():
            break
        time.sleep(0.05)
    assert went.read_text() == "with its copy and the mark\n"
    assert len(list((old.root / MARK).glob("release.*"))) == 1 and "systemctl" not in old.calls()
    settings = old.root / "etc/zab-files/update.toml"
    held = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in
            (settings, settings.with_name("allowed_signers"), old.keys)}  # fmt: skip
    calls = old.calls()
    meanwhile = old.run()  # from a new login, while the install is at work
    assert not ended.exists(), "the install ended before the paste meanwhile was made"
    said = meanwhile.stdout + meanwhile.stderr
    at_work = AT_WORK.format("activating", "loaded")
    assert meanwhile.returncode == 1 and meanwhile.stdout == at_work, said
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in held} == held
    assert old.calls() == calls and old.ran() == 1
    assert len(list((old.root / MARK).glob("release.*"))) == 1  # no copy taken beside its own
    (old.root / "ended").touch()
    for _ in range(200):
        if ended.exists():
            break
        time.sleep(0.05)
    else:
        pytest.fail("the install never ended")
    # the README's account of a lost connection names the line this paste prints
    lost = WORDS[WORDS.index("**A lost connection ends no install, nor does Ctrl-C.**") :]
    lost = lost[: lost.index("**An install cut**")]
    assert ("While the install still runs, a paste stops at its step 1 with `stopped: a first "
            "install is at work on this host …`, and changes nothing") in lost  # fmt: skip
    again = old.run()
    assert again.returncode == 0 and old.ran() == 2, again.stdout + again.stderr


AT_WORK_STATES = ["activating", "active", "deactivating", "reloading", "inactive loaded"]


@pytest.mark.parametrize(
    ("kind", "state"), [*((Host, s) for s in AT_WORK_STATES), (OldHost, "activating")]
)
def test_a_paste_beside_a_first_install_at_work_changes_nothing(tmp_path, kind, state):
    """#1148: whatever the unit's state but `failed`, and `inactive` of a unit that isn't
    loaded (systemctl's `not-found`: none there, or one that ended well and went), step 1
    stops, once the values are checked and before anything is asked of root or changed: on a
    host without the helper, where that unit runs, and on one with it, where it never does but
    is asked of all the same. `inactive` and loaded is a start still queued (the review of
    #1148, N3)."""
    host = kind(tmp_path)
    keys = host.keys.read_text()
    active, _, loaded = state.partition(" ")
    (host.root / "first-install-unit").write_text(f"{active}\n")
    if loaded:
        (host.root / "first-install-load").write_text(f"{loaded}\n")
    done = host.run()
    said = AT_WORK.format(active, loaded or "loaded")  # the unit's states, both (re-review, N5)
    assert done.returncode == 1 and done.stdout == said, done.stdout + done.stderr
    assert host.calls() == "" and host.keys.read_text() == keys
    assert sorted(p.name for p in (host.root / "etc/zab-files").iterdir()) == []
    assert not (host.root / "var").exists() and list((host.root / "tmp").iterdir()) == []


def test_step_1_lets_a_paste_by_a_unit_gone_or_failed_and_stops_at_no_answer(host):
    """A unit not loaded (none, or one that ended well and went) and one that failed (a lost
    run's, which the next launch unloads) let the paste go on. Each paste is made with another
    key's login, so that it stops at step 2, which comes after step 1: the line says that step
    1 let it by (Codex's review of #1148, round 3: no whole bootstrap for it). A systemctl that
    can't say is no answer, with its own line."""
    other = fingerprint(host.other)
    for gone in ("inactive", "failed"):
        (host.root / "first-install-unit").write_text(f"{gone}\n")
        done = host.run(login=other)
        assert done.stdout.splitlines()[1].startswith("stopped: this session logged in with ")
    done = host.run(fail="unit-show-fails")
    assert done.returncode == 1 and done.stdout == (
        "stopped: systemctl can't say whether a first install is at work: nothing was changed; "
        "paste again\n")  # fmt: skip


def test_the_launchers_own_lines_are_named_where_the_readme_reads_first_pys():
    """#1154's last re-review, N2 and N3: each line the launcher says of a unit that may have
    run is named both where the README reads first.py's last line (the listing of its exits)
    and where *After an update by hand* says what is no failed install; and the line of a
    journal it couldn't read to the end sends the reader to the install's own last line, in
    both places."""
    first = (HELPER / "first.py").read_text()
    reading = WORDS[
        WORDS.index("**After any other line, the new release may be in place") : WORDS.index(
            "- **`stopped: this host has the update helper's units"
        )
    ]
    after = WORDS[WORDS.index("**After an update by hand.**") : WORDS.index("**First, before")]
    for said in ("its unit ended otherwise", "systemd-run ended", "its unit's record can't be "
                 "read", "interrupted: "):  # fmt: skip
        assert said in first, said
        assert f"`{said}" in reading and f"`{said}" in after, said
    journal = "the journal couldn't be read to the install's end"
    assert journal in first
    assert WORDS.count(f"`… {journal}: …`") == 2 and "the last of them is the line to read" in WORDS
    assert (f"Where `first.py`'s last line is `… {journal}: …`, the line meant here is the "
            "install's last line in the journal that line names") in after  # fmt: skip


def test_step_1_asks_after_the_unit_first_py_starts():
    """The unit step 1 asks after is the one first.py starts, by its name there."""
    (unit,) = re.findall(r'^UNIT = "([a-z-]+)"$', (HELPER / "first.py").read_text(), re.M)
    assert f"AT=$(systemctl show -p ActiveState --value {unit}.service) &&" in BLOCK
    assert f"LOADED=$(systemctl show -p LoadState --value {unit}.service) ||" in BLOCK
    assert "  case $AT:$LOADED in failed:* | inactive:not-found) ;; *)\n" in BLOCK
    assert f'[ "$UNIT" = {unit} ] ||' in BLOCK  # the release's own, asked before step 3


#: A candidate of 0.2.24 from before #1148: a first.py with `--floor`, and no `--unit`, whose
#: install would run in the session (as the real one's argparse, an unknown option is exit 2).
UNCONFINED = """import sys
if sys.argv[1:2] == ["--floor"]:
    sys.exit(0)
print("usage: zab-files-first-install [-h] [--floor TREE] [release] [tag]", file=sys.stderr)
print("zab-files-first-install: error: unrecognized arguments: " + " ".join(sys.argv[1:]),
      file=sys.stderr)
sys.exit(2)
"""


def test_a_release_whose_install_doesnt_run_in_its_unit_is_refused_before_anything(tmp_path):
    """Codex's review of #1148, round 1: a signed release with a first.py is not enough, since
    the candidates of 0.2.24 tagged before #1148 have one that installs in the session, outside
    the update unit's limits. The block asks the verified copy's `first.py --unit` as `ubuntu`,
    with `--floor`, and a release that doesn't name the unit step 1 asks after is refused with
    nothing changed, and nothing run as root. On a host without python3-venv, whose install is
    the block's step after `--unit` and `--floor`: no apt runs (#1155's review, N4)."""
    host = OldHost(tmp_path, first=UNCONFINED)
    done = host.run(fail="novenv")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "apt-get" not in host.calls() and VENV_INSTALLED not in done.stdout
    assert done.stdout.splitlines()[-1] == (
        "stopped: v0.3.1's first install doesn't run in a unit of its own, zab-files-first-install "
        "(first.py --unit; its line above, if it printed one): name a release whose does, 0.2.24 "
        "or later. Nothing was changed")  # fmt: skip
    assert "unrecognized arguments: --unit" in done.stderr
    host.unchanged()
    assert host.ran() == 0
    entry = "**`stopped: …'s first install doesn't run in a unit of its own …`**"
    assert entry in WORDS  # the README's entry for it


def test_a_paste_that_reaches_the_helpers_lock_has_run_steps_3_and_4_again(old):
    """The other lock a paste can meet: the helper's, which a run of the helper holds to its
    end, and which first.py meets with no unit of a first install at work (step 1). By then
    the paste has run steps 3 and 4 again with its own values, rewriting update.toml and
    allowed_signers, and left its copy under the mark. Nothing else: no user or key made
    again, authorized_keys and the running release as they were, no step after first.py. The
    copies stay until a paste whose first install ends well removes the mark whole. The
    README's entry for that line says so."""
    assert old.run(fail="refused").returncode == 1
    state = old.root / "var/lib/zab-files-update"
    settings = old.root / "etc/zab-files/update.toml"
    signers = settings.with_name("allowed_signers")
    key = (old.root / "etc/zab-files/selftest/id_ed25519").read_bytes()
    before = {path: path.stat().st_mtime_ns for path in (settings, signers)}
    keys, calls = old.keys.read_text(), old.calls()
    with (state / "lock").open("a") as install:  # a run of the helper's, at work
        fcntl.flock(install, fcntl.LOCK_EX)
        done = old.run(
            fail="helper-lock refused",
            SCRATCH="zab-scratch-2",
            REQUEST_URL="https://admin2.example.org/_zab/files-host/request.json",
        )
    out = done.stdout.splitlines()
    assert done.returncode == 1 and len(out) == 6, done.stdout + done.stderr
    assert out[3:5] == ["ok: zab-files-selftest and its key", "ok: update.toml and allowed_signers"]
    assert out[-1].startswith(f"{STOPPED} 1: ")
    assert "first install: another run of the helper holds its lock: nothing was done" in (
        done.stderr)  # fmt: skip
    assert 'scratch = "zab-scratch-2"' in settings.read_text()  # this paste's values
    assert 'request = "https://admin2.example.org/' in settings.read_text()
    assert all(path.stat().st_mtime_ns != mtime for path, mtime in before.items())
    assert len(list((old.root / MARK).glob("release.*"))) == 2  # its copy, beside the first's
    assert (old.root / "etc/zab-files/selftest/id_ed25519").read_bytes() == key
    assert (old.root / "useradd").read_text().count("zab-files-selftest") == 1
    assert old.keys.read_text() == keys and "systemctl" not in old.calls()[len(calls) :]
    assert not (old.root / "opt/zab-files.old").exists()
    again = old.run()  # the lock free: a first install that ends well removes the mark whole
    assert again.returncode == 0 and not (old.root / MARK).exists(), again.stdout + again.stderr
    assert ("`another run of the helper holds its lock`: a run at work, which may have switched. "
            "Wait for it to end (about 7 minutes), then paste again. This paste ran steps 3 and 4 "
            "again before it;") in WORDS  # fmt: skip


@pytest.mark.parametrize("kind", [Host, OldHost])
@pytest.mark.parametrize("pub", ["another key's", "missing"])
def test_the_key_the_block_prints_is_the_half_ssh_offers(tmp_path, kind, pub):
    """#1144. ssh offers the public half held in the private file, never `id_ed25519.pub`.
    Printed, that file would name, beside a private key put back or replaced by hand, a key
    that adding to GitHub never helps, at every paste; and with no such file a `sudo cat` of
    it would end the block under `set -e`, with no `stopped:` line. The block prints the half
    the key's own user derives, with its own
    comment, at both places: a first install's stop for the key, and its last line."""
    host = kind(tmp_path)
    fail = "nopush" if kind is OldHost else ""
    at = -2 if kind is OldHost else -1  # a first install's `stopped:` line comes after the key
    first = host.run(fail=fail)
    key = host.root / "etc/zab-files/selftest/id_ed25519"
    public = key.with_name("id_ed25519.pub")
    made = public.read_text().rstrip("\n")
    assert first.stdout.splitlines()[at] == made and made.endswith(
        " zab-files-selftest@files.example.org"
    )
    if pub == "missing":
        public.unlink()
        offered = made
    else:  # the private key replaced, and the file beside it left: the first key's
        offered = keypair(tmp_path, "put-back").split()
        offered = f"{offered[0]} {offered[1]} zab-files-selftest@files.example.org"
        shutil.copy(tmp_path / "put-back", key)
    again = host.run(fail=fail)
    lines = again.stdout.splitlines()
    assert again.returncode == first.returncode, again.stdout + again.stderr
    assert lines[at] == offered and (pub == "missing" or made not in again.stdout)
    assert "put-back" not in again.stdout and "PRIVATE KEY" not in again.stdout
    if kind is OldHost:
        assert lines[-1].startswith("stopped: that key can't push to zab-scratch yet")


def test_a_key_its_own_user_cant_load_prints_no_key_to_add(host):
    """The same derivation, where it fails: a `stopped:` line that says so, and neither a key
    nor the line that announces one."""
    assert host.run().returncode == 0
    (host.root / "etc/zab-files/selftest/id_ed25519").write_text("a stand-in: no key\n")
    done = host.run()
    last = done.stdout.splitlines()[-1]
    said = "stopped: zab-files-selftest can't derive the selftest's public key from its private one"
    assert done.returncode == 1 and last.startswith(said), done.stdout + done.stderr
    assert "ssh-ed25519 " not in done.stdout and "the selftest's deploy key" not in done.stdout


@pytest.mark.parametrize(
    ("runs", "refused"),
    [("0.2.17", "before"), ("0.2.18rc1", "before"), ("0.2.18", ""), (".2.x", "no release"),
     (None, "no release")],
)  # fmt: skip
def test_a_host_before_the_floor_is_refused_before_anything_changes(tmp_path, runs, refused):
    """#1146: first.py refuses a host that runs a release before its floor, and asked only by
    root's install, after the block's steps 3 and 4, that would leave the selftest's user and
    key, update.toml and allowed_signers. The block asks first, before anything changes, and
    asks first.py itself (`--floor`, run as `ubuntu` from the verified tag's own copy), where a
    comparison of its own in shell would have to keep a candidate's suffix: 0.2.18rc1 is
    before 0.2.18. A version file that names no release, or none at all, is no release a first
    install takes: refused the same way. The block's line claims nothing installed. On a host
    without python3-venv: no apt runs for a host refused, since its install is the block's
    step after the floor (#1155's review, N4)."""
    host = OldHost(tmp_path)
    if runs is None:
        host.version.unlink()
    else:
        host.version.write_text(f'"""zab."""\n\n__version__ = "{runs}"\n')
    (floor,) = re.findall(r'^FLOOR = "(v[0-9.]+)"$', (HELPER / "first.py").read_text(), re.M)
    done = host.run(fail="novenv")
    assert ("apt-get" in host.calls()) == (VENV_INSTALLED in done.stdout) == (not refused)
    said = {"before": f"first install: v{runs} runs, a release before {floor}, whose rollback",
            "no release": f"first install: {host.version} names no release\n"}  # fmt: skip
    if refused:
        assert done.returncode == 1 and said[refused] in done.stderr, done.stdout + done.stderr
        assert done.stdout.splitlines()[-1] == (
            "stopped: no first install of v0.3.1 is made here, as the line above says: nothing "
            "was changed")  # fmt: skip
        entry = "then **`stopped: no first install of v… is made here, as the line above says: "
        assert entry + "nothing was changed`**" in WORDS  # the README's entry for it
        host.unchanged()
        assert host.ran() == 0  # and root ran nothing
    else:
        assert done.returncode == 0 and host.ran() == 1 and floor == "v0.2.18"
    assert "10#" not in BLOCK and "MINOR" not in BLOCK  # no order of releases in shell


def test_with_no_running_tree_the_floor_is_left_to_roots_recovery(old):
    """A first install cut between its switch's renames leaves no /opt/zab-files, and its
    mark: the floor of no tree is root's first.py's to answer, once its recovery has put the
    release back. With no mark the block stops before, at no directory."""
    assert old.run(fail="refused").returncode == 1 and (old.root / MARK).is_dir()
    opt = old.root / "opt"
    (opt / "zab-files").rename(opt / "zab-files.old")
    (opt / "zab-files.new").mkdir()
    done = old.run(fail="refused")
    assert done.returncode == 1 and old.ran() == 2, done.stdout + done.stderr
    assert "names no release" not in done.stderr and "first install: the selftest failed" in (
        done.stderr)  # fmt: skip


@pytest.mark.parametrize(("fail", "said"), [("request", False), ("helper", True)])
def test_systemctls_own_lines_of_a_failed_start_are_said_where_the_block_stops_for_it(
    host, fail, said
):
    """#1139: the helper's run that can't read its request ends nonzero, and systemctl says
    `Job for zab-files-update.service failed …`, which beside the `ok:` line that explains it
    reads as a failure. The block keeps those lines, and prints them only where it stops for
    the failure."""
    done = host.run(fail=fail)
    assert (done.returncode == 1) is said, done.stdout + done.stderr
    assert ("Job for zab-files-update.service failed" in done.stderr) is said, done.stderr
    assert ("its run couldn't read its request" in done.stdout) is not said
