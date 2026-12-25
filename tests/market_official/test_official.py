"""Tests of the built-in marketplace, with a local web server."""

import asyncio
import http.server
import json
import threading

import pytest
from pycordis import Context, Service, ValidationError
from pycordis_market_official import OfficialMarket
from pycordis_market_official.listing import parse_list

LIST = """\
# a plugin
- package: pycordis-hello
  author: Ann
  description:
    en: Says hello
    zh: 打招呼
  blocked: ["1.2"]
- package: pycordis-gone
  author: Bob
  description: { en: Harmful }
  blocked: ["*"]
"""


def release(python=None, yanked=False):
    """Describe the files of a release."""
    return [{"requires_python": python, "yanked": yanked}]


PROJECT = {
    "info": {"project_urls": {"Homepage": "https://example.com"}, "requires_dist": ["pycordis>=0.1", "x; extra == 'y'"]},
    "releases": {
        "1.0": release(), "1.1": release(), "1.2": release(), "1.3": release(yanked=True), "1.4": release(">=99"),
        "2.0rc1": release(), "3.0": [],
    },
}  # fmt: skip


@pytest.fixture
def server():
    """Serve prepared pages, by path."""
    pages = {"requests": [], "/plugins.yml": LIST.encode(), "/pypi/pycordis-hello/json": json.dumps(PROJECT).encode()}

    class Handler(http.server.BaseHTTPRequestHandler):
        """Answers from `pages`."""

        def do_GET(self):  # noqa: N802 - the name is fixed by the library
            """Send a page, a redirect, or an error."""
            page = pages.get(self.path)
            pages["requests"].append(self.path)
            self.send_response(404 if page is None else 302 if isinstance(page, str) else 200)
            if isinstance(page, str):
                self.send_header("Location", page)
            self.end_headers()
            if isinstance(page, bytes):
                self.wfile.write(page)

        def log_message(self, *args):
            """Keep the output of the tests clean."""

    instance = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{instance.server_port}", pages
    instance.shutdown()
    instance.server_close()


class Registry(Service):
    """Receives the marketplace in place of `std:market`."""

    def __init__(self, ctx):
        """Provide the service."""
        super().__init__(ctx, "std:market")
        self.found = {}

    def register(self, name, marketplace):
        """Store the marketplace."""
        self.found[name] = marketplace


async def load(tmp_path, url, address, **config):
    """Load the marketplace, and return it."""
    root = Context()
    await root.use(Registry)
    await root.use(OfficialMarket, {"url": url, "index": f"{address}/pypi", "cache_dir": str(tmp_path / "cache"), **config})
    return root["std:market"].found["official"]


async def test_search(tmp_path, server):
    """Words are found in the name, the author and each language; blocked plugins are hidden."""
    market = await load(tmp_path, f"{server[0]}/plugins.yml", server[0])
    for words in ([], ["HELLO"], ["打招呼"], ["ann", "says"]):
        assert [item.package for item in await market.search(words)] == ["pycordis-hello"]
    assert await market.search(["ann", "bob"]) == []


async def test_newest_suitable_version(tmp_path, server):
    """Blocked, withdrawn, preliminary, empty and unsuitable versions are not offered."""
    market = await load(tmp_path, f"{server[0]}/plugins.yml", server[0])
    item = await market.get("pycordis-hello")
    assert item.version == "1.1" and item.versions == ("1.1", "1.0")
    assert item.homepage == "https://example.com" and item.requires == ("pycordis>=0.1",)
    assert await market.get("pycordis-unknown") is None
    assert (await market.get("pycordis-gone")).is_blocked("1.0")


async def test_list_is_downloaded_once(tmp_path, server):
    """Several questions of one command share a download."""
    address, pages = server
    market = await load(tmp_path, f"{address}/plugins.yml", address)
    await asyncio.gather(*(market.get(name) for name in ("pycordis-hello", "pycordis-gone", "pycordis-unknown")))
    await market.search([])
    assert pages["requests"].count("/plugins.yml") == 1


async def test_unreachable_list(tmp_path, server, caplog):
    """The last copy is used, with a warning that shows its age."""
    address, pages = server
    market = await load(tmp_path, f"{address}/plugins.yml", address)
    assert len(await market.search([])) == 1
    del pages["/plugins.yml"]
    market = await load(tmp_path, f"{address}/plugins.yml", address)
    assert len(await market.search([])) == 1
    assert "cannot be reached" in caplog.text and "copy" in caplog.text
    market = await load(tmp_path, f"{address}/other.yml", address)
    with pytest.raises(OSError, match="cannot be reached"):
        await market.search([])


async def test_local_list(tmp_path, server):
    """The list can be a file, whose changes are seen at once."""
    path = tmp_path / "plugins.yml"
    path.write_text("[]\n")
    market = await load(tmp_path, str(path), server[0])
    assert await market.search([]) == []
    path.write_text(LIST, encoding="utf-8")
    assert len(await market.search([])) == 1


async def test_insecure_addresses(tmp_path, server):
    """Only encrypted connections are used, except on this computer."""
    address, pages = server
    pages["/moved.yml"] = "http://example.com/plugins.yml"
    with pytest.raises(ValidationError, match="https"):
        await load(tmp_path, "http://example.com/plugins.yml", address)
    market = await load(tmp_path, f"{address}/moved.yml", address)
    with pytest.raises(OSError, match="https"):
        await market.search([])


def test_invalid_entries_are_skipped(caplog):
    """A mistake in one entry does not hide the other plugins."""
    text = "- package: ../x\n- 1\n- package: a\n  unknown: 1\n- package: b\n  description: 1\n- package: good\n- package: good\n"
    assert [item.package for item in parse_list(text)] == ["a", "good"]
    assert len(caplog.records) == 4
    with pytest.raises(ValueError):
        parse_list("a: 1\n")
    assert parse_list("# empty\n") == []
