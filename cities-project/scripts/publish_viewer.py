#!/usr/bin/env python3
"""Publish a static copy of the Cities viewer into a public site directory.

The live viewer (`viewer.py`) is a FastAPI app: `viewer_static/index.html` fetches
`/api/cities` and `/api/cities/{name}` from routes served at runtime. A static host
has no such routes, so this script snapshots those two endpoints to JSON on disk and
rewrites the fetches to point at the snapshots relative to the page. The payloads come
from `viewer.city_payload`, so the published data cannot drift from what the live
viewer would have served.

Usage:
    uv run python cities-project/scripts/publish_viewer.py
    uv run python cities-project/scripts/publish_viewer.py --out ../some/other/dir
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import TypedDict

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import viewer  # noqa: E402  (needs PROJECT_DIR on the path first)

DEFAULT_OUT = PROJECT_DIR.parent.parent / "tupoiu.github.io" / "projects" / "cities"

# The section of OVERVIEW.md documenting how to run the local server. It tells the
# reader to run `uv run poe cities-viewer`, which means nothing on the published site.
DROPPED_SECTION = "Viewing a City"

# The absolute API paths baked into the live viewer, and the static files that stand
# in for them. Relative so the page works from any subfolder of the site.
FETCH_REWRITES = [
    ("await fetch(`/api/cities/${name}`)", "await fetch(`api/cities/${name}.json`)"),
    ("await fetch('/api/cities')", "await fetch('api/cities.json')"),
]


class Published(TypedDict):
    cities: list[str]
    files: int
    bytes: int


def drop_section(markdown: str, heading: str) -> str:
    """Remove a `## <heading>` section, up to the next heading of the same level."""
    lines = markdown.splitlines(keepends=True)
    out: list[str] = []
    skipping = False
    for line in lines:
        if line.startswith("## "):
            skipping = line[3:].strip().lower() == heading.lower()
        if not skipping:
            out.append(line)
    return "".join(out)


def rewrite_fetches(html: str) -> str:
    """Point the viewer's two API calls at the static snapshots."""
    for old, new in FETCH_REWRITES:
        if old not in html:
            raise SystemExit(
                f"viewer_static/index.html no longer contains {old!r}. The viewer's "
                "data loading changed; update FETCH_REWRITES before publishing."
            )
        html = html.replace(old, new)
    return html


def publish(out: Path) -> Published:
    cities = viewer.list_cities()
    if not cities:
        raise SystemExit(f"no cities found under {viewer.CITIES_DIR}")

    # Rebuild from scratch so a removed city never lingers in the published copy.
    if out.exists():
        shutil.rmtree(out)
    api = out / "api" / "cities"
    api.mkdir(parents=True)

    (out / "api" / "cities.json").write_text(json.dumps({"cities": cities}) + "\n")
    for name in cities:
        payload = viewer.city_payload(name)
        (api / f"{name}.json").write_text(json.dumps(payload) + "\n")

    html = viewer.INDEX_HTML.read_text()
    (out / "index.html").write_text(rewrite_fetches(html))

    overview = (PROJECT_DIR / "OVERVIEW.md").read_text()
    (out / "OVERVIEW.md").write_text(drop_section(overview, DROPPED_SECTION))

    files = [p for p in out.rglob("*") if p.is_file()]
    return {
        "cities": cities,
        "files": len(files),
        "bytes": sum(p.stat().st_size for p in files),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"directory to publish into, wiped and rebuilt (default: {DEFAULT_OUT})",
    )
    args = parser.parse_args()
    out = args.out.resolve()

    result = publish(out)
    print(f"published {len(result['cities'])} cities to {out}")
    print(f"  cities: {', '.join(result['cities'])}")
    print(f"  {result['files']} files, {result['bytes'] / 1024:.0f} KiB")


if __name__ == "__main__":
    main()
