"""Cheap guards on the hand-written frontend files. There is no build step to catch these."""

import re
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"


@pytest.mark.parametrize("name", ["base.css", "theme.css"])
def test_stylesheet_braces_balance(name: str) -> None:
    """One lost brace silently swallows every rule after it."""
    css = re.sub(r"/\*.*?\*/", "", (FRONTEND / name).read_text(), flags=re.S)
    depth = 0
    for number, line in enumerate(css.splitlines(), start=1):
        depth += line.count("{") - line.count("}")
        assert depth >= 0, f"{name} line {number}: a closing brace has no opening one"
        # Only an @media or @keyframes block nests, and only one level deep.
        assert depth <= 2, f"{name} line {number}: a rule above this line is not closed"
    assert depth == 0, f"{name}: a rule is not closed"


def test_every_imported_module_exists() -> None:
    """A typo in an import path is a blank page, with the error only in the console."""
    for module in FRONTEND.glob("*.js"):
        for target in re.findall(r'from "(\./[^"]+)"', module.read_text()):
            assert (FRONTEND / target).is_file(), f"{module.name} imports missing {target}"


def test_index_html_has_no_inline_script_or_style() -> None:
    """The app's CSP forbids both, so they would be dropped without a visible error."""
    html = (FRONTEND / "index.html").read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert "<style" not in html
    assert not re.search(r'\sstyle="', html)
