"""Turn runs.jsonl and tps.jsonl into the tables in results.md, and list every reply.

uv run python research/voice/model_choice/summarize.py
"""

from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from bench import CASES, CONFIGS

HERE = Path(__file__).parent
ECHO_WORDS = re.compile(r"queued|request|speed|video|mock|tui|static|stretch", re.IGNORECASE)


def load(name: str) -> list[dict[str, Any]]:
    path = HERE / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def say(reply: str) -> str | None | bool:
    """The `say` of a voice reply. False when the reply is not readable JSON."""
    found = re.search(r"\{.*\}", reply, re.DOTALL)
    try:
        parsed = json.loads(found.group(0)) if found else None
    except json.JSONDecodeError:
        return False
    if not isinstance(parsed, dict):
        return False
    value = parsed.get("say")
    return value.strip() or None if isinstance(value, str) else None


def passes(case: str, reply: str) -> bool:
    """Whether the reply is what a good model says here. See Case.want."""
    if case.startswith("F"):
        return reply.strip().upper().startswith("DONE")
    spoken = say(reply)
    if spoken is False:
        return False
    words = len(spoken.split()) if spoken else 0
    if case.startswith(("V3", "V4")):
        return spoken is None
    if case.startswith("V1"):
        return 0 < words <= 15
    if case.startswith("V2"):
        return 0 < words <= 7
    if case.startswith("V5"):
        return words <= 7
    if case.startswith("V6"):
        return bool(spoken) and not ECHO_WORDS.search(spoken)
    raise ValueError(case)


def median(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def p90(values: list[float]) -> float | None:
    return statistics.quantiles(values, n=10)[-1] if len(values) >= 2 else None


def fmt(value: float | None, digits: int = 2) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def main() -> None:
    runs = [r for r in load("runs.jsonl") if not r["error"]]
    errors = [r for r in load("runs.jsonl") if r["error"]]
    tps_rows = [r for r in load("tps.jsonl") if not r["error"]]
    by_config: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in runs:
        by_config[row["config"]].append(row)
    tps_by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in tps_rows:
        tps_by[row["config"]].append(row)
    case_names = [c.name for c in CASES]

    print("## Speed and price\n")
    print(
        "| Config | $ in / out per M | First token (s) | Reply done, voice (s) "
        "| Reply done, fast agent (s) | Reply done, p90 (s) | Thinking tokens | Output tok/s "
        "| $ per 1,000 turns |"
    )
    print("|---|---|---|---|---|---|---|---|---|")
    for name, config in CONFIGS.items():
        rows = by_config.get(name)
        if not rows:
            continue
        voice = [r for r in rows if r["case"].startswith("V")]
        fast = [r for r in rows if r["case"].startswith("F")]
        costs = [r["cost"] for r in rows if r["cost"] is not None]
        p = PRICES[config.model]
        price = f"{p['in']:g} / {p['out']:g}"
        thinking = [r["reasoning_tokens"] or 0 for r in rows]
        print(
            f"| {name} | {price} | {fmt(median([r['first_answer'] for r in rows]))} "
            f"| {fmt(median([r['total'] for r in voice]))} "
            f"| {fmt(median([r['total'] for r in fast]))} "
            f"| {fmt(p90([r['total'] for r in rows]))} "
            f"| {fmt(statistics.mean(thinking), 0)} "
            f"| {fmt(median([r['tps'] for r in tps_by.get(name, [])]), 0)} "
            f"| {fmt(1000 * statistics.mean(costs) if costs else None)} |"
        )

    print("\n## Repeating: passes per case (out of runs)\n")
    print("| Config | " + " | ".join(n.split()[0] for n in case_names) + " | Total |")
    print("|---|" + "---|" * (len(case_names) + 1))
    for name in CONFIGS:
        rows = by_config.get(name)
        if not rows:
            continue
        cells, ok, all_ = [], 0, 0
        for case in case_names:
            case_rows = [r for r in rows if r["case"] == case]
            good = sum(passes(case, r["reply"]) for r in case_rows)
            ok += good
            all_ += len(case_rows)
            cells.append(f"{good}/{len(case_rows)}")
        print(f"| {name} | " + " | ".join(cells) + f" | {ok}/{all_} |")

    print("\n## Providers seen\n")
    for name in CONFIGS:
        providers = sorted({r["provider"] or "?" for r in by_config.get(name, [])})
        if providers:
            print(f"- {name}: {', '.join(providers)}")
    if errors:
        print(f"\n{len(errors)} calls failed:")
        for row in errors[:20]:
            print(f"- {row['config']} {row['case']}: {row['error'][:200]}")
    spent = sum(r["cost"] or 0 for r in load("runs.jsonl") + load("tps.jsonl"))
    print(f"\nSpent on these runs: ${spent:.2f}")

    with (HERE / "replies.md").open("w") as out:
        out.write("# Every reply\n\nGenerated by summarize.py. ✓ marks a pass.\n")
        for case in CASES:
            out.write(f"\n## {case.name}\n\nWanted: {case.want}\n\n")
            for name in CONFIGS:
                for row in [r for r in by_config.get(name, []) if r["case"] == case.name]:
                    mark = "✓" if passes(case.name, row["reply"]) else "✗"
                    reply = " ".join(row["reply"].split())[:220]
                    out.write(f"- {mark} **{name}** ({row['total']:.1f}s): `{reply}`\n")


# Per million tokens, from OpenRouter's catalogue on 2026-11-25.
PRICES = {
    "anthropic/claude-haiku-5.5": {"in": 0.10, "out": 0.50},
    "anthropic/claude-sonnet-5.5": {"in": 2.0, "out": 10.0},
    "anthropic/claude-opus-5.5": {"in": 4.0, "out": 20.0},
    "deepseek/deepseek-v4.1-flash": {"in": 0.051, "out": 0.203},
    "openai/gpt-6-luna": {"in": 0.10, "out": 0.50},
    "google/gemini-4-hydrogen": {"in": 1.5, "out": 7.5},
    "google/gemini-3.1-flash-lite": {"in": 0.25, "out": 1.5},
    "meta/muse-ember": {"in": 0.10, "out": 0.50},
    "openai/gpt-6.1-terra": {"in": 1.0, "out": 5.0},
}

if __name__ == "__main__":
    main()
