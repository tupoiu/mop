#!/usr/bin/env python3
"""Validator: a work must be no longer than a word budget.

The word cap used to be enforced inside `commit_work`, which truncated the Author's
output to fit. That was fatal for any work that isn't prose, so the cap moved out
here: a validator judges a finished work, it never rewrites one. A work that fails
stays in the log and simply never enters the zeitgeist.

Validator contract (see city.py):
    argv[-1] is the path to the committed work.
    exit 0        -> valid
    exit non-zero -> invalid, reason on stderr

Usage:
    python max_words.py --max-words 100 path/to/w0001.md
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="the committed work to judge")
    parser.add_argument("--max-words", type=int, default=100)
    args = parser.parse_args(argv)

    try:
        text = args.work.read_text()
    except OSError as exc:
        print(f"cannot read {args.work}: {exc}", file=sys.stderr)
        return 2

    words = len(text.split())
    if words > args.max_words:
        print(f"{words} words, over the {args.max_words}-word budget", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
