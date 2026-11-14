"""Search-result snippets: a short window of text around a match.

Pure functions, no I/O. Offsets count code points, as Python indexes strings.
"""

import re
from dataclasses import dataclass

CONTEXT_BEFORE = 40
CONTEXT_AFTER = 80
ELLIPSIS = "…"


@dataclass(frozen=True)
class Snippet:
    text: str
    match_start: int
    match_end: int


def find_match(text: str, query: str) -> tuple[int, int] | None:
    """Return the first match of ``query`` in ``text``, or None.

    Case folding is ASCII-only. This is what SQLite's LIKE does.
    """
    if not query:
        return None
    found = re.search(re.escape(query), text, re.IGNORECASE | re.ASCII)
    return (found.start(), found.end()) if found else None


def _collapsed(text: str, i: int) -> bool:
    """True when ``text[i]`` merges into the whitespace before it."""
    return i > 0 and text[i].isspace() and text[i - 1].isspace()


def _step_left(text: str, start: int, budget: int) -> int:
    """Walk back ``budget`` characters, counting a whitespace run once."""
    lo = start
    while lo > 0 and budget > 0:
        lo -= 1
        if not _collapsed(text, lo + 1):
            budget -= 1
    return lo


def _step_right(text: str, end: int, budget: int) -> int:
    """Walk forward ``budget`` characters, counting a whitespace run once."""
    hi = end
    while hi < len(text) and budget > 0:
        if not _collapsed(text, hi):
            budget -= 1
        hi += 1
    return hi


def _cut_left(text: str, start: int, before: int) -> int:
    lo = _step_left(text, start, before)
    if lo == 0 or text[lo - 1].isspace():
        return lo
    # Skip the partial word: start at the next whitespace.
    for i in range(lo, start):
        if text[i].isspace():
            return i
    return lo


def _cut_right(text: str, end: int, after: int) -> int:
    hi = _step_right(text, end, after)
    if hi == len(text) or text[hi].isspace():
        return hi
    # Drop the partial word: stop at the last whitespace.
    for i in range(hi - 1, end - 1, -1):
        if text[i].isspace():
            return i
    return hi


def make_snippet(
    text: str,
    start: int,
    end: int,
    *,
    before: int = CONTEXT_BEFORE,
    after: int = CONTEXT_AFTER,
) -> Snippet:
    """Cut ``text`` around ``[start, end)`` and collapse its whitespace.

    ``before`` and ``after`` count characters after collapsing.
    The returned offsets point at the match inside the snippet text.
    """
    lo = _cut_left(text, start, before)
    hi = _cut_right(text, end, after)
    out: list[str] = []
    out_start = out_end = 0
    # True at the start, so leading whitespace is dropped.
    in_space = True
    for i in range(lo, hi):
        if i == start:
            out_start = len(out)
        if i == end:
            out_end = len(out)
        ch = text[i]
        if not ch.isspace():
            out.append(ch)
            in_space = False
        elif not in_space:
            out.append(" ")
            in_space = True
    if end >= hi:
        out_end = len(out)
    if out and out[-1] == " ":
        out.pop()
    out_end = min(out_end, len(out))
    out_start = min(out_start, out_end)
    body = "".join(out)
    if text[:lo].strip():
        body = ELLIPSIS + body
        out_start += len(ELLIPSIS)
        out_end += len(ELLIPSIS)
    if text[hi:].strip():
        body += ELLIPSIS
    return Snippet(text=body, match_start=out_start, match_end=out_end)
