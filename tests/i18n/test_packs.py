"""Checks the texts that are delivered with the packages."""

import pathlib
import re

import pytest
from pycordis_i18n.pack import read_texts

# Directories with texts.
FOLDERS = sorted((pathlib.Path(__file__).parents[2] / "packages").glob("*/src/*/locales"))
# A text used in the code.
_USE = re.compile(r'(?:\bt|\blazy|\bbind\(\))\(\s*"([a-z0-9_.]+)"')


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda folder: folder.parent.name)
def test_languages_match(folder):
    """English and Chinese have the same texts with the same placeholders, and all of them are used."""
    english, chinese = (read_texts(folder / f"{language}.yml") for language in ("en", "zh"))
    assert english.keys() == chinese.keys()
    for key, text in english.items():
        assert sorted(re.findall(r"\{\w+\}", text)) == sorted(re.findall(r"\{\w+\}", chinese[key])), key
    used = {key for path in folder.parent.glob("*.py") for key in _USE.findall(path.read_text(encoding="utf-8"))}
    assert used == set(english)


def test_packages_with_texts():
    """The packages with commands have language packs."""
    assert {folder.parent.name for folder in FOLDERS} >= {"pycordis_cli", "pycordis_cli_cordis", "pycordis_market"}
