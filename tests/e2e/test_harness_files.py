"""The e2e harness's file-server helper, offline (issue #263)."""

from __future__ import annotations

import re
import subprocess
import sys

import httpx
import pytest

from e2e.harness import files, installed


async def test_file_server_links_raw_and_rendering():
    base = "https://files.example.org"
    answer = (
        f"See [notes]({base}/zab-test/abc/notes-1.md) and {base}/zab-test/abc/notes-1.md#L3, "
        "or https://evil.example/zab-test/abc/notes-1.md."
    )
    assert files.links(answer, base, ".md") == [f"{base}/zab-test/abc/notes-1.md"]
    assert files.links(answer, base, ".md", fragments=True) == [  # scenario 9's line link
        f"{base}/zab-test/abc/notes-1.md",
        f"{base}/zab-test/abc/notes-1.md#L3",
    ]
    assert files.raw_url(f"{base}/a.md?x=1#L3") == f"{base}/a.md?x=1&raw=1"
    with pytest.raises(ValueError):
        await files.fetch("https://evil.example/a.md", base)
    html = '<html><link href="katex.css"><pre><span class="k">def</span></pre></html>'

    def serve(request: httpx.Request) -> httpx.Response:
        """As #266's server: a page only for a browser's navigation, and never with ?raw=1."""
        navigating = request.headers.get("Sec-Fetch-Dest") in ("document", "iframe")
        vary = {"vary": "Sec-Fetch-Dest"}
        if request.url.params.get("raw") == "1" or not navigating:
            plain = {"content-type": "text/plain", **vary}
            return httpx.Response(200, text="# raw $x$", headers=plain)
        rendered = {"content-type": "text/html; charset=utf-8", **vary}
        return httpx.Response(200, text=html, headers=rendered)

    transport = httpx.MockTransport(serve)
    page = await files.fetch(f"{base}/a.md", base, transport=transport)
    assert page.html and files.renders_math(page) and files.highlights_code(page)
    raw = await files.fetch(files.raw_url(f"{base}/a.md"), base, transport=transport)
    assert raw.text == "# raw $x$" and not files.renders_math(raw)  # raw even when navigating
    bytes_ = await files.fetch(f"{base}/a.md", base, navigate=False, transport=transport)
    assert not bytes_.html  # a script's request gets the bytes
    # the deployed server, not the page, decides a skip (reviewer on #286)
    assert page.renderer and raw.renderer and bytes_.renderer
    old = httpx.MockTransport(
        lambda r: httpx.Response(200, text="# x", headers={"content-type": "text/plain"})
    )
    assert not (await files.fetch(f"{base}/a.md", base, transport=old)).renderer


@pytest.mark.parametrize("status,serves", [(404, True), (501, False), (502, False)])
async def test_a_file_server_with_share_links_answers_the_recheck(status, serves):
    """#710: a server before share links has no POST (501); one with them answers 404 for a
    share it doesn't hold."""
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        return httpx.Response(status)

    base = "https://files.example.org"
    assert await files.serves_shares(base, transport=httpx.MockTransport(answer)) is serves
    assert seen == [("POST", f"{base}/_zab/recheck/zab-e2e/{'0' * 40}")]


BASE = "https://files.example.org"
SHA = "0123456789abcdef0123456789abcdef01234567"
SHARE = f"{BASE}/zab-test/{SHA}/shared-1.md"
OWN = f"{BASE}/zab-test/{SHA}/my_notes*v2.md"  # a `_` and a `*` of the path's own


@pytest.mark.parametrize(
    "text,url",
    [
        (f"Here it is: **{SHARE}**", SHARE),  # #775: as the agent answered on the test VM
        (f"*{SHARE}*", SHARE),
        (f"__{SHARE}__", SHARE),
        (f"_{SHARE}_", SHARE),
        (f"The link {SHARE}** opens it.", SHARE),  # followed by the end of an emphasis
        (f"**The link: {SHARE}**.", SHARE),  # ... and a full stop
        (f"~~{SHARE}~~", SHARE),
        (f"`{SHARE}`", SHARE),
        (f"**{OWN}**", OWN),
        (f"_{OWN}_", OWN),
        (f"__{OWN}__, or *{OWN}*", OWN),
        (f"[{OWN}]({OWN})", OWN),
    ],
)
def test_a_link_in_emphasis_is_read_without_it(text, url):
    assert files.links(text, BASE, ".md") == [url]


def test_a_link_with_a_fragment_in_emphasis_keeps_the_fragment():
    assert files.links(f"**{OWN}#L3**", BASE, ".md", fragments=True) == [f"{OWN}#L3"]


def test_the_commit_of_a_file_server_link():
    assert files.commit_of(SHARE) == SHA
    assert files.commit_of(f"{BASE}/zab-test/{SHA}/") == SHA
    assert files.commit_of(f"{BASE}/zab-test/{SHA}") == SHA
    assert files.commit_of(f"{BASE}/{SHA}/shared-1.md") is None  # no repository
    assert files.commit_of(f"{BASE}/zab-test/{SHA[:12]}/shared-1.md") is None
    assert files.commit_of(f"{BASE}/zab-test/main/shared-1.md") is None


async def test_listed_shares_reads_what_zab_share_list_prints(monkeypatch):
    """The parser against `zab share --list`'s own code (`zab.tools.share.listing`), GitHub
    and git answered here: a file, a folder and a file, and a share made elsewhere."""
    from zab.tools import share

    other, elsewhere = "b" * 40, "c" * 40
    refs = {"20261103-120000-0a1b2c3d": SHA, "20261103-120500-4e5f6a7b": other, "x": elsewhere}
    made = {
        SHA: ("2026-11-03T12:00:00+00:00", ["my_notes*v2.md"]),
        other: ("2026-11-03T12:05:00+00:00", ["notes/", "a.md"]),
    }

    async def on_github(ws, top, remote, prefix=share.SHARE_REFS):
        return refs if prefix == share.SHARE_REFS else {}

    async def describe(ws, top, sha):
        return made.get(sha, ("(made elsewhere)", []))

    monkeypatch.setattr(share, "on_github", on_github)
    monkeypatch.setattr(share, "describe", describe)
    text = await share.listing(None, "/repo", BASE, "zab-test", "origin")
    listed = files.listed_shares(text)
    assert listed == {SHA: "my_notes*v2.md", other: "notes/, a.md", elsewhere: "?"}, text
    refs.clear()
    none = await share.listing(None, "/repo", BASE, "zab-test", "origin")
    assert none == "This repository has no share links." and files.listed_shares(none) == {}


TOKEN = "abcdabcdabcdabcdabcdabcdabcdabcd"  # noqa: S105 - a test token, low entropy for the export scan


async def test_listed_live_reads_the_live_links_zab_share_list_prints(monkeypatch):
    """#1109: `zab share --list` prints the live links first, which `listed_live` reads and
    `listed_shares` leaves out; the shares made under one are listed as shares."""
    from zab.tools import share

    refs = {
        share.SHARE_REFS: {"live.dash.20261121-120000-0a1b2c3d": SHA},
        share.LIVE_REFS: {f"dash/{TOKEN}": SHA},
    }

    async def on_github(ws, top, remote, prefix=share.SHARE_REFS):
        return refs[prefix]

    async def describe(ws, top, sha):
        return "2026-11-21T12:00:00+00:00", ["dash.html"]

    async def opened_before(ws, top, remote, label, token, sha):
        return "dash.html"  # the path the URL was given out with (its `Opens:` line)

    monkeypatch.setattr(share, "on_github", on_github)
    monkeypatch.setattr(share, "describe", describe)
    monkeypatch.setattr(share, "opened_before", opened_before)
    text = await share.listing(None, "/repo", BASE, "zab-test", "origin")
    assert files.listed_live(text) == {"dash": f"{BASE}/zab-test/live/{TOKEN}/dash.html"}, text
    assert files.listed_shares(text) == {SHA: "dash.html"}


@pytest.mark.parametrize("status,serves", [(400, True), (404, False), (501, False)])
async def test_a_file_server_with_live_links_refuses_a_malformed_token(status, serves):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        return httpx.Response(status)

    assert await files.serves_live(BASE, transport=httpx.MockTransport(answer)) is serves
    assert seen == [("POST", f"{BASE}/_zab/recheck/zab-e2e/live/probe")]


async def test_a_live_links_hop_is_read_without_following_it():
    def answer(request: httpx.Request) -> httpx.Response:
        if "/live/" in request.url.path:
            headers = {"location": f"/zab-test/{SHA}/dash.html", "cache-control": "no-store"}
            return httpx.Response(302, headers=headers)
        return httpx.Response(200, text="followed")

    transport = httpx.MockTransport(answer)
    hop = await files.hop(f"{BASE}/zab-test/live/{TOKEN}/dash.html", BASE, transport=transport)
    assert hop == files.Hop(302, f"{BASE}/zab-test/{SHA}/dash.html", "no-store")
    gone = httpx.MockTransport(lambda r: httpx.Response(404))
    assert (await files.hop(f"{BASE}/zab-test/live/{TOKEN}/", BASE, transport=gone)).target == ""
    with pytest.raises(ValueError):
        await files.hop(f"https://evil.example/zab-test/live/{TOKEN}/", BASE)


# ------------------------------------------------- an answer's narrow link, scenario 9 (#1596)

PAGE, FIG, KEPT = "page-1/index.html", "page-1/fig.png", "kept-1.txt"
LINK = f"{BASE}/zab-test/{SHA}/{PAGE}"


def narrow_host(**broken: bool):
    """A file server holding a narrow snapshot as #1596 makes it, as the files host answers it
    (`workshop/files/server.py`: a listing of links, `Not found` for any other path); each
    `broken` flag makes it answer as a snapshot it shouldn't be."""
    at = f"/zab-test/{SHA}/"
    listing = f'<ul><li><a href="{at}page-1/">page-1/</a></li>'
    if broken.get("lists_kept"):
        listing += f'<li><a href="{at}{KEPT}">{KEPT}</a></li>'
    files_ = {
        PAGE: (200, "text/html; charset=utf-8", "<img src=fig.png>"),
        FIG: (200, "image/png", "\x89PNG"),
        "": (200, "text/html; charset=utf-8", listing + "</ul>"),
    }
    if broken.get("whole"):
        files_[KEPT] = (200, "text/plain; charset=utf-8", "KEPT-1")
    if broken.get("no_folder"):
        del files_[FIG]
    if broken.get("page_as_text"):
        files_[PAGE] = (200, "text/plain; charset=utf-8", "<img src=fig.png>")

    def serve(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(at)
        status, kind, body = files_.get(path, (404, "text/plain; charset=utf-8", "Not found\n"))
        return httpx.Response(status, text=body, headers={"content-type": kind})

    return httpx.MockTransport(serve)


async def test_an_answers_narrow_link_passes_on_a_host_serving_only_what_it_linked():
    """#1596's part of scenario 9, offline: the checks it makes, against a host answering as
    the files host answers a narrow snapshot."""
    await files.opens_only_what_it_linked(
        LINK, BASE, page=PAGE, beside=FIG, other=KEPT, transport=narrow_host()
    )


@pytest.mark.parametrize(
    ("broken", "says"),
    [
        ("whole", f"{KEPT}, not linked: HTTP 200"),  # a whole snapshot: the file opens
        ("lists_kept", "lists ['kept-1.txt', 'page-1']"),
        ("no_folder", f"{FIG}, beside the page: HTTP 404"),  # the page came without its folder
        ("page_as_text", f"{LINK}: HTTP 200, text/plain"),
    ],
)
async def test_an_answers_narrow_link_fails_on_a_host_serving_more_or_less(broken, says):
    with pytest.raises(AssertionError, match=re.escape(says)):
        await files.opens_only_what_it_linked(
            LINK, BASE, page=PAGE, beside=FIG, other=KEPT, transport=narrow_host(**{broken: True})
        )


async def test_an_answers_narrow_link_is_checked_on_the_rigs_file_server_alone():
    """Only `ZAB_E2E_FILES_URL`'s host is fetched, and only a link to the page itself."""
    for link in (f"https://evil.example/zab-test/{SHA}/{PAGE}", f"{BASE}/zab-test/{SHA}/x.html"):
        with pytest.raises(ValueError, match="not a file-server link"):
            await files.opens_only_what_it_linked(link, BASE, page=PAGE, beside=FIG, other=KEPT)


@pytest.mark.parametrize("probe", [installed.NARROW_SNAPSHOTS, installed.REVOKE_ANSWERS])
def test_the_probes_of_narrow_snapshots_and_their_revocation_answer_for_this_tree(probe):
    """The scenario asks the installed zab whether it narrows (`installed.NARROW_SNAPSHOTS`),
    and whether it revokes answers' links (`installed.REVOKE_ANSWERS`): this tree's answer
    True."""
    out = subprocess.run(  # noqa: S603 - a fixed snippet of the harness, as the VM runs it
        [sys.executable, "-c", probe], capture_output=True, text=True
    )
    assert out.stdout.strip() == "True", out.stderr
