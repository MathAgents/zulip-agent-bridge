"""The deploy keys each admin run's provisioning leaves on the rig's test repositories, removed by
the setup (#1352).

Every run launches the test workshops' VMs afresh, and `!provision repos` (A5, A9) or an
adoption's chain (A20) gives each VM a deploy key on its row's repository, titled
`zab ws-<slug>`. The teardown terminates the VMs and leaves their keys. A5's two repositories
reached 101 keys each on Dec 7, past the one page of 100 that provision_repos.py read then, and
its repeat run failed. So the setup deletes each key titled exactly `zab ws-<slug>` from the
repositories of `SLUGS`, a fixed list, read from no roster, setting or answer of GitHub's.

**Whose keys they are.** GitHub doesn't say which VM a key belongs to, and the prune doesn't
guess: it runs once `terminate_participants` has ended every VM of the test workshops, which
raises, and so stops the setup before the prune, when one is left. The runner holds the admin
rig's lock by then (`e2e.run.rig_locks`), so no other admin run launches one meanwhile. The setup
terminates them in the rig's region alone (`ZAB_ADMIN_E2E_REGION`), and the repositories are
global: a VM that an aborted run left in another region, before the rig's region was changed,
loses its key too. No run uses such a VM (#1353's Codex, round 3).

**What is left alone:** a key of any other title, and every other repository, the participant
rig's `MathAgents/zab-test` among them, whose one VM keeps its key. A list that names any other
is refused before a call is made (`repositories`).

**What stops the run** (`NotPruned`), nothing deleted after it: a repository that GitHub names
otherwise (renamed or moved: its old name redirects) or that isn't private, so that the list is
wrong; and a deletion GitHub refuses or that fails, with `gh`'s own words.

**What is only noted,** and the setup goes on: a repository, or its keys, that can't be read
(`_NotRead`), with `gh`'s own words, none of its keys deleted. A 404 is a repository the token
doesn't cover, or one that isn't there yet, which `provision_repos.py` creates in A5 or A20 when
the token may: a stop here would keep the run from it. No token, or no `gh` that can be run, is
noted too, and nothing more is asked of GitHub.

Every call goes to github.com, with the rig's token alone. A dry run makes the same reads and
deletes nothing.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from typing import Any

from e2e.admin.harness.ending import RETIRE_KEEPER
from e2e.admin.harness.gate import Gate
from e2e.admin.harness.release import Local, local
from e2e.admin.harness.upgrade import Token, _token_env, allowed, gh_api

ORG = "MathAgents"
#: The rows whose repositories a run's VMs get a deploy key on: A5's two (`!provision repos
#: all`), A20's late joiner (its `!adopt-spare` chain runs provision_repos.py) and A9's keeper.
SLUGS = ("zab-test-a", "zab-test-b", "zab-test-d", RETIRE_KEEPER)


class NotPruned(RuntimeError):
    """The deploy keys can't be pruned as this module says: the run stops there."""


class _NotRead(NotPruned):
    """A read of GitHub that was refused or failed: noted, that repository left alone."""


def repositories(slugs: Iterable[str]) -> list[tuple[str, str]]:
    """Each slug's repository and the one title of its keys, or `NotPruned` when any is not a
    row of the admin rig's, `MathAgents/zab-test-<…>`: a workshop's participant, say, or
    `zab-test`, the participant rig's."""
    found = [(f"{ORG}/{slug}", f"zab ws-{slug}") for slug in slugs]
    for repo, _ in found:
        if not (allowed(repo) and repo.startswith(f"{ORG}/zab-test-")):
            raise NotPruned(f"{repo}: not one of the admin rig's test repositories")
    return found


def page_filter(title: str) -> str:
    """`gh --jq`'s filter for a page of keys: `page <its keys>`, then the id of each key titled
    exactly `title`. The titles are compared by jq, never split from a title's own text (a
    U+2028 in one ends a line for Python's `splitlines`: #1353's Codex)."""
    return f'"page \\(length)", (.[] | select(.title == {json.dumps(title)}) | .id)'


def _why(done: Any) -> str:
    """What `gh` said last, GitHub's own words on a refusal, or its exit when it said nothing."""
    return " ".join(done.stderr.strip().splitlines()[-1:])[-300:] or f"exit {done.returncode}"


def prune(gate: Gate, token: Token, run: Local = local) -> list[str]:
    """Each key titled exactly `zab ws-<slug>` deleted from `MathAgents/<slug>`, for every slug
    of `SLUGS`; a line per repository, each also noted, one that can't be read too. `NotPruned`
    stops the run (module doc)."""
    said: list[str] = []

    def note(line: str) -> None:
        said.append(line)
        gate.note(line)

    def ask(*args: str, timeout: float = 60, failed: type[NotPruned] = _NotRead) -> str:
        done = run(gh_api(*args), env=_token_env(token), timeout=timeout)
        if not done.ok:
            raise failed(_why(done))
        return done.stdout

    repos = repositories(SLUGS)
    if not token:  # never `gh`'s own login or another variable's token in its place
        note("deploy keys: not pruned, the rig's GitHub token is empty")
        return said
    if run is local and shutil.which("gh") is None:  # as `upgrade._tools`: no frame holds the
        note("deploy keys: not pruned, no `gh` on the PATH")  # environment, its token
        return said
    for repo, title in repos:
        gone = 0
        try:
            gate.read(f"github GET repos/{repo}")
            seen = ask(f"repos/{repo}", "--jq", "[.full_name, .private] | @tsv")
            full, _, private = seen.strip().partition("\t")
            if full.lower() != repo.lower():  # renamed or moved: its old name redirects
                raise NotPruned(f"GitHub names it {full or 'nothing'}")
            if private != "true":
                raise NotPruned("it isn't private")
            gate.read(f"github GET repos/{repo}/keys, every page")
            listed = ask("--paginate", f"repos/{repo}/keys?per_page=100", "--jq",
                         page_filter(title), timeout=120).split("\n")  # fmt: skip
            pages = [int(line[5:]) for line in listed if line.startswith("page ")]
            stale = [line for line in listed if line.isascii() and line.isdigit()]
            for key_id in stale:
                if gate.write(f"github DELETE repos/{repo}/keys/{key_id} ({title})"):
                    ask("--silent", "-X", "DELETE", f"repos/{repo}/keys/{key_id}",
                        failed=NotPruned)  # fmt: skip
                    gone += 1
        except _NotRead as exc:  # before any of its deletions
            note(f"{repo}: deploy keys not read, none deleted: {exc}")
            continue
        except NotPruned as exc:
            raise NotPruned(f"{repo}: deploy keys not pruned: {exc} (deleted: {gone})") from None
        except OSError as exc:  # `gh` itself can't be run, found or not: the setup goes on
            why = f"`gh` can't be run ({type(exc).__name__})"
            note(f"{repo}: deploy keys not pruned, nor any after it: {why} (deleted: {gone})")
            return said
        deleted = "none (dry run)" if gate.dry_run else gone
        note(f"{repo}: deploy keys read: {sum(pages)}, pages: {len(pages)}; "
             f"titled {title}: {len(stale)}, deleted: {deleted}")  # fmt: skip
    return said
