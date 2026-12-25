"""Tests of the helpers shared with the other packages."""

import pytest
from pycordis.utils import hyphenate


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("fooBar", "foo-bar"),
        ("FooBar", "foo-bar"),
        ("foo_bar", "foo-bar"),
        ("foo-bar", "foo-bar"),
        ("HTTPServer", "http-server"),
        ("foo:driver", "foo:driver"),
        ("a.fooBar", "a.foo-bar"),
        ("", ""),
    ],
)
def test_hyphenate(name, expected):
    """Words are separated by hyphens."""
    assert hyphenate(name) == expected
