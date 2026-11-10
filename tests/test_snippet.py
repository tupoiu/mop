"""Snippet windows and match offsets for text search (app/snippet.py)."""

import pytest

from app.snippet import ELLIPSIS, Snippet, find_match, make_snippet


def _highlighted(s: Snippet) -> str:
    return s.text[s.match_start : s.match_end]


def _snippet_for(text: str, query: str) -> Snippet:
    span = find_match(text, query)
    assert span is not None
    return make_snippet(text, *span)


def test_short_text_is_returned_whole() -> None:
    s = _snippet_for("Hello world", "world")
    assert s == Snippet(text="Hello world", match_start=6, match_end=11)


def test_find_match_folds_ascii_case_only() -> None:
    assert find_match("Hello World", "wORLD") == (6, 11)
    assert find_match("100% sure", "0%") == (2, 4)
    assert find_match("abc", "") is None
    assert find_match("abc", "x") is None
    # SQLite LIKE folds ASCII only, so this must not match either.
    assert find_match("ÉCOLE", "école") is None


def test_long_text_is_cut_at_whitespace_with_ellipses() -> None:
    words = " ".join(f"word{i:02d}" for i in range(60))
    s = _snippet_for(words, "word30")
    assert s.text.startswith(ELLIPSIS + "word")
    assert s.text.endswith(ELLIPSIS)
    assert _highlighted(s) == "word30"
    # Whole words only on both cut sides.
    inner = s.text.strip(ELLIPSIS)
    assert all(len(w) == 6 for w in inner.split(" "))
    assert len(inner[: inner.index("word30")]) <= 40
    assert len(inner[inner.index("word30") + 6 :]) <= 80


def test_no_whitespace_falls_back_to_a_hard_cut() -> None:
    text = "x" * 100 + "NEEDLE" + "y" * 200
    s = _snippet_for(text, "needle")
    assert s.text == ELLIPSIS + "x" * 40 + "NEEDLE" + "y" * 80 + ELLIPSIS
    assert _highlighted(s) == "NEEDLE"


def test_whitespace_runs_collapse_and_offsets_follow() -> None:
    text = "\n\n  first\n\n\tline   with\r\n\r\n  gaps   and   the  target  here  \n\n"
    s = _snippet_for(text, "target")
    assert s.text == "first line with gaps and the target here"
    assert _highlighted(s) == "target"


def test_match_spanning_a_whitespace_run_collapses_inside() -> None:
    s = make_snippet("one two\n\n\nthree four", 4, 15)
    assert s.text == "one two three four"
    assert _highlighted(s) == "two three"


def test_multibyte_text_keeps_offsets_in_code_points() -> None:
    text = "🙂 " * 30 + "naïve café\n\n日本語 TARGET 🎉 " + "ü " * 60
    s = _snippet_for(text, "target")
    assert _highlighted(s) == "TARGET"
    assert s.text.startswith(ELLIPSIS)
    assert s.text.endswith(ELLIPSIS)
    assert "\n" not in s.text
    assert "  " not in s.text


@pytest.mark.parametrize("pad", [0, 1, 39, 40, 41, 79, 80, 81, 200])
def test_offsets_hold_for_every_cut_position(pad: int) -> None:
    text = "a " * pad + "Match" + "\n b" * pad
    s = _snippet_for(text, "match")
    assert _highlighted(s) == "Match"
    assert not s.text.startswith(" ")
    assert not s.text.endswith(" ")
