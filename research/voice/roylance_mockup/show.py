"""Print the scenario's trace as text. Uses estimated clip lengths, so it needs no audio."""

from __future__ import annotations

import importlib
import sys

from . import vclock
from .fakes import EstimateSpeaker


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "scenario"
    scenario = importlib.import_module(f".{name}", __package__)
    for event in vclock.run(scenario.run(EstimateSpeaker())):
        text = event["text"].splitlines()[0][:110] if event["text"] else ""
        role = event.get("role", event["kind"])
        sys.stdout.write(f"{event['t']:6.2f}  {event['actor']:<11} {role:<10} {text}\n")


if __name__ == "__main__":
    main()
