"""Measure output speed: one long reply per run, so decoding dominates the time.

    uv run python research/voice/model_choice/tps.py [--repeats N] [config ...]

Tokens per second is the answer tokens over the time from the first answer token
to the end. Results are appended to tps.jsonl.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
from bench import CONFIGS, URL, Config, api_key

OUT = Path(__file__).parent / "tps.jsonl"
PROMPT = (
    "Write a plain-prose explanation, about 500 words, of how a kettle switches itself off "
    "when the water boils. No headings or lists."
)


async def run_one(client: httpx.AsyncClient, config: Config) -> dict[str, Any]:
    body = {
        "model": config.model,
        "messages": [{"role": "user", "content": PROMPT}],
        "stream": True,
        "usage": {"include": True},
        **config.extra,
    }
    start = time.perf_counter()
    first = first_answer = last = None
    text = ""
    usage: dict[str, Any] = {}
    provider = error = None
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
                    if delta.get("reasoning") or delta.get("content"):
                        first = first if first is not None else now
                    if delta.get("content"):
                        first_answer = first_answer if first_answer is not None else now
                        last = now
                        text += delta["content"]
    total = time.perf_counter() - start
    details = usage.get("completion_tokens_details") or {}
    answer_tokens = (usage.get("completion_tokens") or 0) - (details.get("reasoning_tokens") or 0)
    decode = (last or total) - (first_answer or total)
    return {
        "config": config.name,
        "provider": provider,
        "first": first,
        "first_answer": first_answer,
        "total": total,
        "answer_tokens": answer_tokens,
        "reasoning_tokens": details.get("reasoning_tokens"),
        "tps": answer_tokens / decode if decode > 0 else None,
        "cost": usage.get("cost"),
        "words": len(text.split()),
        "error": error,
        "at": time.time(),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("configs", nargs="*")
    args = parser.parse_args()
    names = args.configs or [n for n, c in CONFIGS.items() if not c.patch]
    headers = {"Authorization": f"Bearer {api_key()}"}
    async with httpx.AsyncClient(headers=headers, timeout=180) as client:

        async def run_config(config: Config) -> None:
            for _ in range(args.repeats):
                row = await run_one(client, config)
                with OUT.open("a") as out:
                    out.write(json.dumps(row) + "\n")
                print(
                    f"{config.name:28} first {row['first_answer'] or 0:5.2f}s "
                    f"total {row['total']:5.2f}s tps {row['tps'] or 0:6.1f} "
                    f"{row['provider']} {row['error'] or ''}"
                )

        await asyncio.gather(*(run_config(CONFIGS[n]) for n in names))


if __name__ == "__main__":
    asyncio.run(main())
