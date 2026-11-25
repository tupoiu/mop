"""Replay logged voice-call prompts against several models on OpenRouter.

Each case is one model call from a real call log: the same system prompt and the
same transcript. Each run streams, and records the time to the first token, the
time to the first answer token, the total time, the tokens and the reply.

    uv run python research/voice/model_choice/bench.py [--repeats N] [config ...]

Results are appended to runs.jsonl, one line per call.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
LOGS = ROOT / "voice-logs"
URL = "https://openrouter.ai/api/v1/chat/completions"
OUT = HERE / "runs.jsonl"


@dataclass(frozen=True)
class Case:
    """One logged model call, and the reply a good model gives."""

    name: str
    log: str
    line: int
    want: str


CALL_2026 = "20261121T202633Z_mFoNVXUSt2hbp2Vy.jsonl"
CALL_1330 = "20261121T133031Z_NkyTu4T60leuKR1X.jsonl"

CASES = [
    Case("V1 first ask", CALL_2026, 13, "speak: a short acknowledgement"),
    Case("V2 instruction", CALL_2026, 59, "speak: an acknowledgement of 7 words or fewer"),
    Case("V3 echo report", CALL_2026, 101, "silent: the report restates the user's ask"),
    Case("V4 echo report 2", CALL_2026, 109, "silent: 'Got it, both modes' was the repeat"),
    Case("V5 more detail", CALL_1330, 71, "7 words or fewer: no rephrasing of what was said"),
    Case("V6 can you hear", CALL_1330, 86, "speak: 'yes', no restating the queued request"),
    Case("F1 fragment", CALL_2026, 74, "DONE: a fragment needs no lookup"),
    Case("F2 own words", CALL_2026, 84, "DONE: the search found the user's own words"),
    Case("F3 own words 2", CALL_2026, 94, "DONE: nothing new to report"),
]


@dataclass(frozen=True)
class Config:
    name: str
    model: str
    extra: dict[str, Any] = field(default_factory=dict)
    # Replaces text in the logged system prompt: (old, new) pairs.
    patch: tuple[tuple[str, str], ...] = ()


# The prompt changes from research/voice/repeating-claude-ideas.md, ideas 1-3.
PROMPT_FIX = (
    (
        "- Never report something a report in your chat already says, in your words or anyone "
        "else's.",
        "- Never report something a report in your chat already says, in your words or anyone "
        "else's.\n- Never report what the user said in this call. They know it. A search result "
        "that is the user's words from this call is not a fact.",
    ),
    (
        "(a greeting, an instruction, an opinion, general knowledge)",
        "(a greeting, an instruction, a fragment of an instruction, an opinion, general knowledge)",
    ),
    (
        "If a report only confirms what you already said, say nothing.",
        "If a report only confirms what you already said, say nothing. A report that restates "
        "what the user asked for is not new.",
    ),
)

LOW = {"reasoning": {"effort": "low"}}
CONFIGS = {
    c.name: c
    for c in [
        Config("haiku-5.5", "anthropic/claude-haiku-5.5"),
        Config("haiku-5.5 low", "anthropic/claude-haiku-5.5", LOW),
        Config("sonnet-5.5", "anthropic/claude-sonnet-5.5"),
        Config("sonnet-5.5 low", "anthropic/claude-sonnet-5.5", LOW),
        Config("opus-5.5", "anthropic/claude-opus-5.5"),
        Config("opus-5.5 low", "anthropic/claude-opus-5.5", LOW),
        Config("deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash"),
        Config(
            "deepseek-v4.1-flash fastest",
            "deepseek/deepseek-v4.1-flash",
            {"provider": {"sort": "latency"}},
        ),
        Config("gpt-6-luna", "openai/gpt-6-luna"),
        Config("gpt-6-luna low", "openai/gpt-6-luna", LOW),
        Config("gemini-4-hydrogen low", "google/gemini-4-hydrogen", LOW),
        Config("gemini-3.1-flash-lite", "google/gemini-3.1-flash-lite"),
        Config("muse-ember", "meta/muse-ember"),
        Config("haiku-5.5 +prompt fix", "anthropic/claude-haiku-5.5", patch=PROMPT_FIX),
        # Round 2, after round 1 put Gemini 4 Hydrogen ahead.
        Config("gemini-4-hydrogen", "google/gemini-4-hydrogen"),
        Config(
            "gemini-4-hydrogen minimal",
            "google/gemini-4-hydrogen",
            {"reasoning": {"effort": "minimal"}},
        ),
        Config("gpt-6.1-terra low", "openai/gpt-6.1-terra", LOW),
        Config("sonnet-5.5 low +prompt fix", "anthropic/claude-sonnet-5.5", LOW, patch=PROMPT_FIX),
        Config(
            "deepseek-v4.1-flash fastest +prompt fix",
            "deepseek/deepseek-v4.1-flash",
            {"provider": {"sort": "latency"}},
            patch=PROMPT_FIX,
        ),
    ]
}


def api_key() -> str:
    for line in (ROOT / ".env").read_text().splitlines():
        name, _, value = line.partition("=")
        if name.strip() == "OPENROUTER_API_KEY":
            return value.strip().strip("'\"")
    raise SystemExit("OPENROUTER_API_KEY is not in .env")


def logged_call(case: Case) -> dict[str, Any]:
    lines = (LOGS / case.log).read_text().splitlines()
    entry = json.loads(lines[case.line])
    if entry.get("type") != "model":
        raise SystemExit(f"{case.name}: line {case.line} is not a model call")
    return entry


def patched(system: str, patch: tuple[tuple[str, str], ...]) -> str:
    for old, new in patch:
        if old not in system:
            raise SystemExit(f"prompt fix does not apply: {old[:60]!r}")
        system = system.replace(old, new)
    return system


async def run_one(
    client: httpx.AsyncClient, config: Config, case: Case, entry: dict[str, Any]
) -> dict[str, Any]:
    system = entry["system"]
    # The voice prompt has no rule to patch for fast agents and the other way round.
    patch = tuple((o, n) for o, n in config.patch if o in system)
    body = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": patched(system, patch)},
            {"role": "user", "content": entry["prompt"]},
        ],
        "stream": True,
        "usage": {"include": True},
        **config.extra,
    }
    start = time.perf_counter()
    first = first_answer = None
    text, reasoning = "", ""
    usage: dict[str, Any] = {}
    provider = None
    error = None
    try:
        async with client.stream("POST", URL, json=body) as response:
            if response.status_code != 200:
                error = f"HTTP {response.status_code}: {(await response.aread())[:300]!r}"
            else:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    provider = chunk.get("provider", provider)
                    usage = chunk.get("usage") or usage
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        now = time.perf_counter() - start
                        if delta.get("reasoning") or delta.get("reasoning_details"):
                            first = first if first is not None else now
                            reasoning += delta.get("reasoning") or ""
                        if delta.get("content"):
                            first = first if first is not None else now
                            first_answer = first_answer if first_answer is not None else now
                            text += delta["content"]
    except httpx.HTTPError as exc:
        error = f"{type(exc).__name__}: {exc}"
    total = time.perf_counter() - start
    details = usage.get("completion_tokens_details") or {}
    return {
        "config": config.name,
        "model": config.model,
        "case": case.name,
        "provider": provider,
        "first": first,
        "first_answer": first_answer,
        "total": total,
        "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"),
        "reasoning_tokens": details.get("reasoning_tokens"),
        "cost": usage.get("cost"),
        "reply": text,
        "reasoning_chars": len(reasoning),
        "error": error,
        "at": time.time(),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--cases", nargs="*", default=None)
    parser.add_argument("configs", nargs="*")
    args = parser.parse_args()
    configs = [CONFIGS[n] for n in args.configs] if args.configs else list(CONFIGS.values())
    cases = [c for c in CASES if not args.cases or c.name.split()[0] in args.cases]
    entries = {c.name: logged_call(c) for c in cases}
    headers = {"Authorization": f"Bearer {api_key()}"}
    # One request at a time per config, configs side by side. Each repeat runs every
    # case before the next repeat, so a slow minute hits every case alike.
    async with httpx.AsyncClient(headers=headers, timeout=120) as client:

        async def run_config(config: Config) -> list[dict[str, Any]]:
            rows = []
            for _ in range(args.repeats):
                for case in cases:
                    row = await run_one(client, config, case, entries[case.name])
                    rows.append(row)
                    with OUT.open("a") as out:
                        out.write(json.dumps(row) + "\n")
                    print(
                        f"{config.name:28} {case.name:18} "
                        f"{row['total']:5.2f}s {row['error'] or row['reply'][:70]!r}"
                    )
            return rows

        await asyncio.gather(*(run_config(c) for c in configs))


if __name__ == "__main__":
    asyncio.run(main())
