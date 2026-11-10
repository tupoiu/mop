#!/usr/bin/env python3
"""Orientation map for whoever plans refactors. See ROADMAP, "Coding agents".

Prints three tables as Markdown:
- churn: which files changed most in the last N commits
- coupling: which files keep changing in the same commit
- fan-in: which app modules the most other modules import

Usage: python scripts/codebase_map.py [--commits 200] [--top 15]
"""

from __future__ import annotations

import argparse
import ast
import subprocess
from collections import Counter
from itertools import combinations
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# A commit that touches more files than this is a sweep. It says nothing about coupling.
MAX_FILES_PER_COMMIT = 12
MIN_SHARED_COMMITS = 3
SKIP_SUFFIXES = (".lock", ".png", ".jpg", ".db")


def commits(limit: int) -> list[list[str]]:
    """Files touched by each of the last `limit` commits, newest first."""
    out = subprocess.run(
        ["git", "log", f"-n{limit}", "--name-only", "--format=%x00"],
        cwd=REPO,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = []
    for chunk in out.split("\x00"):
        files = [
            line
            for line in chunk.splitlines()
            if line and not line.endswith(SKIP_SUFFIXES) and (REPO / line).exists()
        ]
        if files:
            result.append(files)
    return result


def churn(history: list[list[str]]) -> Counter[str]:
    return Counter(f for files in history for f in files)


def coupling(history: list[list[str]], counts: Counter[str]) -> list[tuple[str, str, int, float]]:
    """Pairs changed together, with the share of the rarer file's commits they cover."""
    pairs: Counter[tuple[str, str]] = Counter()
    for files in history:
        if len(files) <= MAX_FILES_PER_COMMIT:
            pairs.update(combinations(sorted(files), 2))
    rows = [
        (a, b, n, n / min(counts[a], counts[b]))
        for (a, b), n in pairs.items()
        if n >= MIN_SHARED_COMMITS
    ]
    return sorted(rows, key=lambda r: (-r[3], -r[2]))


def fan_in(package: Path) -> Counter[str]:
    """How many modules of the package import each of its modules."""
    name = package.name
    importers: dict[str, set[str]] = {}
    for path in package.rglob("*.py"):
        module = ".".join(path.relative_to(package.parent).with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text())):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                targets = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            elif isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            for target in targets:
                if target.startswith(f"{name}."):
                    importers.setdefault(target, set()).add(module)
    modules = {
        ".".join(p.relative_to(package.parent).with_suffix("").parts) for p in package.rglob("*.py")
    }
    modules |= {m.removesuffix(".__init__") for m in modules}
    return Counter({t: len(who - {t}) for t, who in importers.items() if t in modules})


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--commits", type=int, default=200)
    parser.add_argument("--top", type=int, default=15)
    args = parser.parse_args()

    history = commits(args.commits)
    counts = churn(history)

    print(f"## Churn (last {len(history)} commits)\n")
    print(table(["file", "commits"], [[f, str(n)] for f, n in counts.most_common(args.top)]))

    print("\n## Coupling (changed in the same commit)\n")
    rows = coupling(history, counts)[: args.top]
    print(
        table(
            ["file A", "file B", "together", "share"],
            [[a, b, str(n), f"{share:.0%}"] for a, b, n, share in rows],
        )
    )
    print(
        "\nShare: of the commits that touch the rarer file, how many also touch the other."
        " A high share across layers hints at a contract that lives in two places."
    )

    print("\n## Fan-in (app modules by number of importers)\n")
    print(
        table(
            ["module", "imported by"],
            [[m, str(n)] for m, n in fan_in(REPO / "app").most_common(args.top)],
        )
    )


if __name__ == "__main__":
    main()
