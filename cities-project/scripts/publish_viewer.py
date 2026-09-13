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

# Image URLs in a payload look like `/api/cities/{city}/{kind}/{file}.png`, served at
# runtime by viewer.py's routes. On a static host there are no routes, so the bytes
# are copied to that same path under the out dir; this maps the URL's `{kind}` back
# to the folder inside the city that holds the file.
ASSET_DIRS = {"images": "log", "and_scene": "and_scene"}

# A static host has no routes, so `/projects/cities/vienna` can only work if a real
# `vienna/index.html` sits there. Each city gets a copy of the page with this tag
# injected: one directory deeper, `<base href="../">` makes every relative URL —
# the API snapshots, the images, the city links — resolve exactly as they do from
# the root page, so the copy needs no other rewriting.
HEAD_CLOSE = "</head>"
CITY_BASE_TAG = '<base href="../">\n'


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


def add_base_tag(html: str) -> str:
    """Insert `<base href="../">` so a city page resolves URLs like the root page."""
    if HEAD_CLOSE not in html:
        raise SystemExit(
            f"viewer_static/index.html no longer contains {HEAD_CLOSE!r}, so the "
            "city pages cannot be given a <base> tag. Update CITY_BASE_TAG."
        )
    return html.replace(HEAD_CLOSE, CITY_BASE_TAG + HEAD_CLOSE, 1)


def relativise(payload: dict) -> dict:
    """Make the payload's image URLs relative to the page.

    `rewrite_fetches` handles the URLs written into the HTML, but these ones ride in
    the data. They are absolute (`/api/...`) so the live server can serve them from
    any page; the published site sits in a subfolder, where an absolute path would
    resolve against the domain root and 404.
    """
    for work in payload["works"]:
        if work["image"]:
            work["image"] = work["image"].removeprefix("/")
    scene = payload.get("and_scene")
    if scene:
        scene["images"] = [url.removeprefix("/") for url in scene["images"]]
    return payload


def asset_sources(payload: dict) -> list[tuple[str, Path]]:
    """(relative url, source file) for every image a relativised payload references."""
    urls = [work["image"] for work in payload["works"] if work["image"]]
    scene = payload.get("and_scene")
    if scene:
        urls += scene["images"]
    sources = []
    for url in urls:
        _, _, city, kind, filename = url.split("/")
        sources.append((url, viewer.CITIES_DIR / city / ASSET_DIRS[kind] / filename))
    return sources


def copy_assets(payload: dict, out: Path) -> None:
    """Copy every image the payload points at into the published tree.

    A payload can only name a file `viewer.city_payload` found on disk, so a miss here
    means the two have drifted — fail rather than publish a page full of dead images.
    """
    for url, src in asset_sources(payload):
        if not src.is_file():
            raise SystemExit(
                f"payload references {url!r} but {src} does not exist. The viewer's "
                "asset layout changed; update ASSET_DIRS before publishing."
            )
        dest = out / url
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)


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
        payload = relativise(viewer.city_payload(name))
        (api / f"{name}.json").write_text(json.dumps(payload) + "\n")
        copy_assets(payload, out)

    html = rewrite_fetches(viewer.INDEX_HTML.read_text())
    (out / "index.html").write_text(html)
    city_html = add_base_tag(html)
    for name in cities:
        (out / name).mkdir(parents=True, exist_ok=True)
        (out / name / "index.html").write_text(city_html)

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
