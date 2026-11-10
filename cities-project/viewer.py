#!/usr/bin/env python3
"""Web viewer for Cities — read-only window onto a City's log, zeitgeist and archive.

Usage:
    uvicorn cities_viewer:app        # from cities-project/
    python viewer.py --port 8010     # or run directly

Serves one page listing every city under `cities/`, and for each city the complete
log in order, annotated with the ledger: when a work was committed, when (or if) it
was evicted from the zeitgeist, and what the Author could still see at the end.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from city import City

HERE = Path(__file__).resolve().parent
CITIES_DIR = HERE / "cities"
INDEX_HTML = HERE / "viewer_static" / "index.html"
OVERVIEW_MD = HERE / "OVERVIEW.md"


def list_cities() -> list[str]:
    if not CITIES_DIR.is_dir():
        return []
    return sorted(p.name for p in CITIES_DIR.iterdir() if (p / "city.json").exists())


def read_ledger(city: City) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return (per-work ledger facts, the raw ordered event list)."""
    facts: dict[str, dict[str, Any]] = {}
    events: list[dict[str, Any]] = []
    if not city.ledger_file.exists():
        return facts, events
    for line in city.ledger_file.read_text().splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        events.append(entry)
        work = facts.setdefault(entry["work_id"], {})
        if entry["event"] == "commit":
            work["created"] = entry.get("created")
            work["words"] = entry.get("words")
            work["truncated"] = entry.get("truncated", False)
        elif entry["event"] == "evict":
            work["evicted"] = entry.get("evicted")
    return facts, events


def city_payload(name: str) -> dict[str, Any]:
    path = CITIES_DIR / name
    if not (path / "city.json").exists():
        raise HTTPException(status_code=404, detail=f"no such city: {name}")
    city = City(path)
    facts, events = read_ledger(city)
    live = {p.stem for p in city.zeitgeist_works()}
    # Not hard-coded to .md: a code-viz city's works are .py, and a stale glob
    # here would silently report every archived work as still remembered.
    archived = {p.stem for p in city.archive.glob(city.work_glob)}

    works = []
    for entry in city.log_works():
        work_id = entry.stem
        text = entry.read_text().strip()
        fact = facts.get(work_id, {})
        # A work may be repaired after the fact: a sibling w{index}_repaired.py (and
        # usually a matching .png) saved next to the original. Flag it so the page can
        # tag it, and prefer the repaired render since the original often has none.
        repaired = (city.log / f"{work_id}_repaired.py").exists()
        # A code-viz work renders to a sibling .png next to its source; expose a URL
        # when one exists so the page can show the rendered output.
        if (city.log / f"{work_id}_repaired.png").exists():
            image = f"/api/cities/{name}/images/{work_id}_repaired.png"
        elif (city.log / f"{work_id}.png").exists():
            image = f"/api/cities/{name}/images/{work_id}.png"
        else:
            image = None
        works.append({
            "id": work_id,
            "n": int(work_id[1:]),
            "text": text,
            "words": fact.get("words", len(text.split())),
            "truncated": fact.get("truncated", False),
            "created": fact.get("created"),
            "evicted": fact.get("evicted"),
            "image": image,
            "repaired": repaired,
            "state": "zeitgeist" if work_id in live else
                     ("archive" if work_id in archived else "log"),
        })

    return {
        "name": name,
        "config": city.config,
        "works": works,
        "events": events,
        "counts": {
            "log": len(works),
            "zeitgeist": len(live),
            "archive": len(archived),
        },
        "and_scene": and_scene_payload(name, path),
    }


def and_scene_payload(name: str, path: Path) -> dict[str, Any] | None:
    """The `and_scene` finale, if a city has one: a folder of assets keyworded
    `and_scene` (a composite render and its source) plus an optional NOTES.md.

    Returns None when there's no `and_scene/` folder, so the page shows nothing.
    """
    scene_dir = path / "and_scene"
    if not scene_dir.is_dir():
        return None
    images = sorted(p.name for p in scene_dir.glob("*and_scene*.png"))
    sources = sorted(scene_dir.glob("*and_scene*.py"))
    notes = scene_dir / "NOTES.md"
    return {
        "images": [f"/api/cities/{name}/and_scene/{n}" for n in images],
        "sources": [{"name": p.name, "text": p.read_text()} for p in sources],
        "notes": notes.read_text() if notes.exists() else None,
    }


app = FastAPI(title="Cities Viewer")


@app.get("/api/cities")
def api_cities() -> dict[str, list[str]]:
    return {"cities": list_cities()}


@app.get("/api/cities/{name}")
def api_city(name: str) -> dict[str, Any]:
    if "/" in name or name.startswith("."):
        raise HTTPException(status_code=400, detail="bad city name")
    return city_payload(name)


@app.get("/api/cities/{name}/images/{filename}")
def api_city_image(name: str, filename: str) -> FileResponse:
    if "/" in name or name.startswith(".") or "/" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="bad path")
    if not filename.endswith(".png"):
        raise HTTPException(status_code=400, detail="only .png images are served")
    path = CITIES_DIR / name / "log" / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"no such image: {filename}")
    return FileResponse(path, media_type="image/png")


@app.get("/api/cities/{name}/and_scene/{filename}")
def api_scene_image(name: str, filename: str) -> FileResponse:
    if "/" in name or name.startswith(".") or "/" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="bad path")
    if not filename.endswith(".png"):
        raise HTTPException(status_code=400, detail="only .png images are served")
    path = CITIES_DIR / name / "and_scene" / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"no such image: {filename}")
    return FileResponse(path, media_type="image/png")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(INDEX_HTML)


@app.get("/OVERVIEW.md")
def overview() -> FileResponse:
    """The page shows this in a collapsible box; served here so the local viewer
    matches the published copy, which has OVERVIEW.md sitting next to index.html."""
    if not OVERVIEW_MD.exists():
        raise HTTPException(status_code=404, detail="no OVERVIEW.md")
    return FileResponse(OVERVIEW_MD, media_type="text/markdown")


@app.get("/{name}")
def city_page(name: str) -> FileResponse:
    """Deep link to one city: same page, which reads the city out of the URL.

    Declared last so it cannot shadow the routes above; a name that is not a city
    404s rather than serving the page for a URL the viewer could not honour.
    """
    if name not in list_cities():
        raise HTTPException(status_code=404, detail=f"no such city: {name}")
    return FileResponse(INDEX_HTML)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
