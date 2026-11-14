"""Run the scenario with real speech clips and write the debugger page.

Run from `research/voice`:  uv run --no-project python -m roylance_mockup.build [scenario module]

A scenario with `PACED = True` runs once for each of Roylance's paces. The page has a picker.
"""

from __future__ import annotations

import base64
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from . import vclock
from .engine import Event
from .tts import HERE, PACE, SPEEDUPS, PiperSpeaker, faster

WRAPPER = '<!doctype html>\n<html lang="en">\n<meta charset="utf-8">\n' + (
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n{page}\n</html>\n'
)


def call_end(events: list[Event]) -> float:
    return max(e["t"] + e.get("dur", 0.0) * (e["kind"] == "user_start") for e in events) + 0.5


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "scenario"
    scenario = importlib.import_module(f".{name}", __package__)
    speedups = SPEEDUPS if getattr(scenario, "PACED", False) else (0,)
    runs: list[dict[str, Any]] = []
    paths: dict[str, Path] = {}
    for speedup in speedups:
        speaker = PiperSpeaker(faster(speedup))
        events = vclock.run(scenario.run(speaker))
        paths.update(speaker.paths)
        label = f"{speedup}% faster" if speedup else f"Base ({PACE['roylance']})"
        runs.append({"label": label, "events": events, "end": call_end(events)})
        sys.stdout.write(f"{label}: {len(events)} events, call ends at {runs[-1]['end']:.1f} s\n")
    clips = sorted({e["clip"] for run in runs for e in run["events"] if "clip" in e})
    data = {
        "runs": runs,
        "clips": {c: base64.b64encode(paths[c].read_bytes()).decode() for c in clips},
    }
    payload = json.dumps(data).replace("</", "<\\/")
    page = (HERE / "template.html").read_text().replace("__DATA__", payload)
    page = page.replace("__TABTITLE__", scenario.TITLE.title())
    page = page.replace("__NOTES__", (HERE / f"{name}.notes.html").read_text())
    for key in ("TITLE", "LEDE"):
        page = page.replace(f"__{key}__", getattr(scenario, key))
    dist = HERE / "dist"
    dist.mkdir(exist_ok=True)
    (dist / f"{scenario.SLUG}.html").write_text(page)
    (dist / f"{scenario.SLUG}-standalone.html").write_text(WRAPPER.format(page=page))
    sys.stdout.write(f"{len(runs)} runs, {len(clips)} clips, {len(page) / 1e6:.1f} MB\n")


if __name__ == "__main__":
    main()
