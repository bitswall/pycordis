"""Tests of the service `std:market`."""

import pytest
from fakes import FakeManager, FakeMarketplace, add_plugin, listing, options
from pycordis import Context, ValidationError
from pycordis_include import Document
from pycordis_market import Listing, Market, MarketError

ENTRY = "# says hello\n- id: hello\n  # the component\n  name: pycordis_hello\n"


async def setup(folder, *listings, **config):
    """Create an application with a marketplace called `test`."""
    (folder / "index").mkdir(exist_ok=True)
    (folder / "site").mkdir(exist_ok=True)
    root = Context()
    await root.use(FakeManager, folder)
    await root.use(Market, options(**config))
    if listings:
        root["std:market"].register("test", FakeMarketplace(*listings))
    return root, root["std:market"], root["std:package_manager"]


async def test_search_asks_every_marketplace(tmp_path):
    """Results name their marketplace, and a failure does not hide the others."""
    root, market, _ = await setup(tmp_path, listing("pycordis-a"), listing("pycordis-b"))
    market.register("second", FakeMarketplace(listing("pycordis-a")))
    market.register("broken", FakeMarketplace(error=OSError("no network")))
    found = await market.search(["a"])
    assert [(offer.market, offer.listing.package) for offer in found.offers] == [("test", "pycordis-a"), ("second", "pycordis-a")]
    assert found.problems == {"broken": "no network"}
    found = await market.search([], market="second")
    assert len(found.offers) == 1 and not found.problems
    with pytest.raises(MarketError, match='no marketplace "third"'):
        await market.search([], market="third")


async def test_marketplace_leaves_with_its_plugin(tmp_path):
    """A marketplace is an effect of the component that registers it."""
    root, market, _ = await setup(tmp_path)
    fiber = root.inject(["std:market"], lambda ctx: ctx.std.market.register("other", FakeMarketplace()) and None)
    await fiber
    assert market.names() == ["other"]
    with pytest.raises(ValueError, match="already"):
        market.register("other", FakeMarketplace())
    await fiber.dispose()
    assert market.names() == []


async def test_short_names(tmp_path):
    """The prefix `pycordis-` may be omitted, and an exact name comes first."""
    _, market, _ = await setup(tmp_path, listing("pycordis-a"), listing("b"), listing("pycordis-b"))
    assert [offer.listing.package for offer in (await market.find("a")).offers] == ["pycordis-a"]
    assert [offer.listing.package for offer in (await market.find("B")).offers] == ["b"]
    assert (await market.find("c")).offers == []


async def test_install_adds_the_example(tmp_path):
    """The entry of the plugin is copied with its comments."""
    (tmp_path / "index").mkdir()
    add_plugin(tmp_path / "index", "pycordis-hello", files={"entry.yml": ENTRY})
    (tmp_path / "cordis.yml").write_bytes(b"# mine\n- id: a\n  # x\n  name: a\n")
    _, market, manager = await setup(tmp_path)
    result = await market.install(listing("pycordis-hello"), allow_source=False)
    assert manager.calls == [({"pycordis-hello": "==1.0"}, False)]
    assert (tmp_path / "cordis.yml").read_bytes().decode() == "# mine\n- id: a\n  # x\n  name: a\n\n" + ENTRY
    assert result.path == tmp_path / "cordis.yml" and result.entries == ["hello"]
    result = await market.install(listing("pycordis-hello"))
    assert result.entries == ["hello"] and not result.added


async def test_install_without_example(tmp_path):
    """A plugin without an example gets an entry in which every line has a comment."""
    (tmp_path / "index").mkdir()
    add_plugin(tmp_path / "index", "pycordis-plain")
    _, market, _ = await setup(tmp_path)
    await market.install(listing("pycordis-plain", description={"en": "Plain # text\nwith lines"}))
    text = (tmp_path / "cordis.yml").read_text()
    assert Document(text).data == [{"id": "plain", "name": "pycordis_plain"}]
    assert "# Plain # text with lines\n- id: plain\n  # " in text


@pytest.mark.parametrize("example", [
    "- id: x\n  name: os:system\n", "- id: x\n  name: ./evil.py\n", "a: 1\n", "- [\n", "- id: x\n  name: !!py 1\n", "",
    "- id: x\n  name: pycordis_group\n  config:\n    - id: y\n      name: os\n",
])  # fmt: skip
async def test_example_of_other_components_is_ignored(tmp_path, example):
    """An example may only declare components of the plugin itself."""
    (tmp_path / "index").mkdir()
    add_plugin(tmp_path / "index", "pycordis-hello", files={"entry.yml": example})
    _, market, _ = await setup(tmp_path)
    await market.install(listing("pycordis-hello"))
    assert Document((tmp_path / "cordis.yml").read_text()).data == [{"id": "hello", "name": "pycordis_hello"}]


async def test_install_without_config(tmp_path):
    """The config file is left alone on request."""
    (tmp_path / "index").mkdir()
    add_plugin(tmp_path / "index", "pycordis-hello")
    _, market, _ = await setup(tmp_path)
    result = await market.install(listing("pycordis-hello"), configure=False)
    assert result.path is None and not (tmp_path / "cordis.yml").exists()


async def test_broken_config_prevents_the_installation(tmp_path):
    """Nothing is installed if the entry could not be added afterwards."""
    (tmp_path / "cordis.yml").write_text("a: [\n")
    _, market, manager = await setup(tmp_path)
    with pytest.raises(MarketError, match="cordis.yml"):
        await market.install(listing("pycordis-hello"))
    assert manager.calls == []


async def test_blocked_versions(tmp_path):
    """A blocked version is refused, whichever marketplace blocks it."""
    _, market, manager = await setup(tmp_path, listing("pycordis-a", "1.3", blocked=("<1.2", "1.3")))
    offered = (await market.find("a")).offers[0].listing
    for version in ("1.1", "1.3"):
        with pytest.raises(MarketError, match="blocked"):
            await market.install(offered, version)
    with pytest.raises(MarketError, match="blocked"):
        await market.install(listing("pycordis-a", "1.3"))
    assert not offered.is_blocked("1.2") and listing("a", blocked=("*",)).is_blocked("9.dev1")
    assert manager.calls == []


async def test_version_is_required(tmp_path):
    """A marketplace must say which version it offers."""
    _, market, _ = await setup(tmp_path)
    with pytest.raises(MarketError, match="version"):
        await market.install(listing("pycordis-a", None))


async def test_remove(tmp_path):
    """The entries go first, and return if the package cannot be removed."""
    (tmp_path / "index").mkdir()
    add_plugin(tmp_path / "index", "pycordis-hello", files={"entry.yml": ENTRY})
    _, market, manager = await setup(tmp_path)
    await market.install(listing("pycordis-hello"))
    assert [plugin.name for plugin in await market.plugins()] == ["pycordis-hello"]
    manager.failure = RuntimeError("in use")
    with pytest.raises(RuntimeError, match="in use"):
        await market.remove("hello")
    assert (tmp_path / "cordis.yml").read_text() == ENTRY
    manager.failure = None
    result = await market.remove("hello")
    assert result.entries == ["hello"] and not Document((tmp_path / "cordis.yml").read_text()).data
    assert await market.plugins() == []
    with pytest.raises(MarketError, match="not installed"):
        await market.remove("hello")


async def test_updates(tmp_path):
    """Newer versions of installed plugins are found and installed together."""
    (tmp_path / "index").mkdir()
    for name in ("pycordis-a", "pycordis-b", "pycordis-c"):
        for version in ("1.0", "2.0"):
            add_plugin(tmp_path / "index", name, version)
    _, market, manager = await setup(tmp_path, listing("pycordis-a", "2.0"), listing("pycordis-b", "1.0", blocked=("1.0",)))
    for name in ("pycordis-a", "pycordis-b", "pycordis-c"):
        await manager.install({name: "==1.0"})
    status = {item.package.name: item for item in (await market.status()).plugins}
    assert status["pycordis-a"].update == "2.0" and not status["pycordis-a"].blocked
    assert status["pycordis-b"].blocked and status["pycordis-b"].update is None
    assert status["pycordis-c"].update is None and status["pycordis-c"].markets == []
    manager.calls.clear()
    await market.update({"pycordis-a": "2.0"})
    assert manager.calls == [({"pycordis-a": "==2.0"}, None)]


async def test_marketplace_plugins(tmp_path):
    """A plugin with `market.yml` is a marketplace, which is loaded from the file of the same name."""
    (tmp_path / "index").mkdir()
    example = "# a marketplace\n- id: other\n  # its component\n  name: pycordis_other\n"
    add_plugin(tmp_path / "index", "pycordis-other", files={"market.yml": example})
    _, market, _ = await setup(tmp_path)
    result = await market.install(listing("pycordis-other"))
    assert result.path == tmp_path / "market.yml" and (tmp_path / "market.yml").read_text() == example
    assert not (tmp_path / "cordis.yml").exists()


async def test_loads_marketplaces(tmp_path, register):
    """Built-in marketplaces are loaded unless `market.yml` declares the same identifier."""

    def component(ctx, config):
        """Register a marketplace with the configured name."""
        ctx.std.market.register(config, FakeMarketplace())

    component.inject = ["std:market"]
    name = register("market", component)
    builtin = [{"id": "official", "name": name, "config": "official"}]
    _, market, _ = await setup(tmp_path, builtin=builtin)
    assert market.names() == []
    assert await market.load() == {} and market.names() == ["official"]
    await market.load()
    (tmp_path / "market.yml").write_text(
        f"- {{id: official, name: '{name}', disabled: true}}\n- {{id: b, name: '{name}', config: b}}\n- {{id: c, name: missing_module}}\n"
    )
    _, market, _ = await setup(tmp_path, builtin=builtin)
    problems = await market.load()
    assert market.names() == ["b"] and list(problems) == ["market.yml"] and "missing_module" in problems["market.yml"]


def test_listing_is_cleaned():
    """Text of a marketplace cannot control the terminal, and cannot name anything but a package."""
    item = Listing(package="Pycordis_A", author="A\x1b[2K\rme\u202e", description={"en": "x\ny" + "z" * 5000})
    assert item.package == "pycordis-a" and item.author == "A[2Kme" and item.description["en"].startswith("x y")
    assert len(item.description["en"]) <= 500
    for options in ({"package": "../a"}, {"package": "a", "version": "x y"}, {"package": "a", "blocked": ("?",)}):
        with pytest.raises(ValueError):
            Listing(**options)


async def test_options(tmp_path):
    """Mistakes in the options are reported."""
    for config in ({"config_file": 1}, {"unknown": 1}, {"builtin": [1]}):
        with pytest.raises(ValidationError):
            await Context().use(Market, config)
