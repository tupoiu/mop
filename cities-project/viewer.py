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
from city import City
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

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
    archived = {p.stem for p in city.archive.glob("w*.md")}

    works = []
    for entry in city.log_works():
        work_id = entry.stem
        text = entry.read_text().strip()
        fact = facts.get(work_id, {})
        works.append({
            "id": work_id,
            "n": int(work_id[1:]),
            "text": text,
            "words": fact.get("words", len(text.split())),
            "truncated": fact.get("truncated", False),
            "created": fact.get("created"),
            "evicted": fact.get("evicted"),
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
