"""Tests of language packs and the service `std:i18n`."""

import logging

import pytest
from pycordis import Context, ValidationError
from pycordis_i18n import I18n, Pack, detect_language, get_fallbacks, parse_language
from pycordis_i18n import language as language_module


@pytest.fixture
def pack(tmp_path):
    """Create the texts of a plugin called `demo`."""
    folder = tmp_path / "demo" / "locales"
    folder.mkdir(parents=True)
    (folder / "en.yml").write_text("greet: Hello {name}\nonly: English\ngroup:\n  inner: Inside\n")
    (folder / "zh.yml").write_text("greet: 你好，{name}\ngroup:\n  inner: 里面\n", encoding="utf-8")
    return Pack(tmp_path / "demo" / "plugin.py")


@pytest.mark.parametrize(("text", "expected"), [
    ("zh", "zh"), ("zh_CN.UTF-8", "zh-cn"), ("ZH-Hans-CN", "zh-hans-cn"), ("de_DE@euro", "de-de"), ("C", "en"),
    ("C.UTF-8", "en"), ("POSIX", "en"),
])  # fmt: skip
def test_parse_language(text, expected):
    """Every usual way to write a language is understood."""
    assert parse_language(text) == expected


@pytest.mark.parametrize("text", ["", "z", "../zh", "zh/..", "中文", "zh-"])
def test_parse_invalid_language(text):
    """A language becomes a file name, so nothing else is accepted."""
    with pytest.raises(ValueError):
        parse_language(text)


def test_fallbacks():
    """A region falls back to its language, and everything to English."""
    assert get_fallbacks("zh-hans-cn") == ("zh-hans-cn", "zh-hans", "zh", "en")
    assert get_fallbacks("en-us") == ("en-us", "en")


def test_detect_language(monkeypatch):
    """The variable of pycordis precedes the system, and a mistake in it does no harm."""
    monkeypatch.setattr(language_module, "_get_system_language", lambda: "fr_FR")
    monkeypatch.setenv("PYCORDIS_LANG", "zh_CN")
    assert detect_language() == "zh-cn"
    for value in ("", "??"):
        monkeypatch.setenv("PYCORDIS_LANG", value)
        assert detect_language() == "fr-fr"
    monkeypatch.setattr(language_module, "_get_system_language", lambda: None)
    assert detect_language() == "en"


def test_texts_without_service(pack, monkeypatch):
    """A plugin also has its texts without the service."""
    t = pack.bind()
    assert t("greet", name="Ann") == "Hello Ann" and t("group.inner") == "Inside"
    monkeypatch.setenv("PYCORDIS_LANG", "zh-TW")
    assert t("greet", name="Ann") == "你好，Ann" and t("only") == "English" and t("missing") == "missing"
    assert pack.bind(language="en")("greet", name="Ann") == "Hello Ann"


def test_placeholders(pack):
    """Values are inserted as they are, and cannot insert others."""
    t = pack.bind()
    assert t("greet", name="{other} {name.__class__}", other="x") == "Hello {other} {name.__class__}"
    assert t("greet") == "Hello {name}" and t("greet", name=1) == "Hello 1"


async def test_service_changes_the_language(pack, monkeypatch):
    """All plugins follow the service, also in texts created before."""
    monkeypatch.delenv("PYCORDIS_LANG")
    ctx = Context()
    t = pack.bind(ctx)
    text = t.lazy("greet", name="Ann")
    await ctx.use(I18n, {"language": "zh"})
    service = ctx["std:i18n"]
    assert str(text) == f"{text}" == "你好，Ann" and t.language == service.language == "zh"
    service.use("en")
    assert str(text) == "Hello Ann"
    with pytest.raises(ValueError):
        service.use("../zh")


async def test_other_plugins_add_languages(pack, tmp_path, monkeypatch):
    """A language can come from another plugin, and leaves with it."""
    monkeypatch.delenv("PYCORDIS_LANG")
    ctx = Context()
    await ctx.use(I18n, {"language": "fr"})
    t = pack.bind(ctx)
    assert t("group.inner") == "Inside"
    path = tmp_path / "fr.yml"
    path.write_text("greet: Bonjour {name}\n")

    def french(ctx):
        """Add French texts, from a file and from a map."""
        ctx.std.i18n.add("demo", "fr", path)
        ctx.std.i18n.add("demo", "fr", {"group": {"inner": "Dedans"}})

    fiber = ctx.inject(["std:i18n"], french)
    await fiber
    assert t("greet", name="Ann") == "Bonjour Ann" and t("group.inner") == "Dedans" and t("only") == "English"
    await fiber.dispose()
    assert t("greet", name="Ann") == "Hello Ann"
    with pytest.raises(ValueError, match="text"):
        ctx["std:i18n"].add("demo", "fr", {"a": 1})


def test_broken_pack(pack, tmp_path, caplog):
    """A mistake in one language is logged, and English is used."""
    (tmp_path / "demo" / "locales" / "zh.yml").write_text("no: 1\n")
    with caplog.at_level(logging.WARNING):
        assert pack.bind(language="zh")("only") == "English"
        assert pack.bind(language="zh")("only") == "English"
    assert len(caplog.records) == 1 and "zh.yml" in caplog.text


async def test_options():
    """Mistakes in the options are reported, and no language means that of the system."""
    for config in ({"language": 1}, {"language": "??"}, {"other": 1}, []):
        with pytest.raises(ValidationError):
            await Context().use(I18n, config)
    ctx = Context()
    await ctx.use(I18n, {"language": None})
    assert ctx["std:i18n"].language == "en"
