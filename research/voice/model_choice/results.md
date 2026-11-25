# Which model for the voice call

Written by Claude, 2026-11-25. Measured through OpenRouter from the dev container.

## The answer

Gemini 4 Hydrogen at low reasoning effort (`google/gemini-4-hydrogen`) stopped the repeating.
It passed 53 of the 54 checks. Haiku 5.5, the model in use, passed 10 of 27.
Its replies are 0.36 s slower at the median, and its slow replies are faster (p90 3.7 s, Haiku 4.1 s).
It costs 10 times as much as Haiku: $3.39 per 1,000 model calls.
The logged calls made 5 to 20 model calls a minute, so a 10-minute call costs $0.17 to $0.68.

Haiku, Sonnet, Opus and DeepSeek do not stop it. Opus stops the fast agents' echo only, and it is the slowest.

It needs one code change. `OpenRouterBackend.complete` sends no reasoning setting.
At the default effort Hydrogen thinks four times as long: 4.05 s, and 22 of 27.

## Speed, price and quality

Each row is 9 logged prompts, 3 runs each (Hydrogen low: 6 runs each).
"Reply done" is the time until the whole reply is in. The engine waits for all of it before it speaks.

| Model and setting | $ in / out per M | First answer token (s) | Reply done, Roylance (s) | Reply done, fast agent (s) | Reply done, p90 (s) | Thinking tokens | Output tok/s | $ per 1,000 calls | Checks passed |
|---|---|---|---|---|---|---|---|---|---|
| **gemini-4-hydrogen, low** | 1.5 / 7.5 | 2.19 | 2.45 | 2.23 | 3.68 | 108 | 161 | 3.39 | **53/54** |
| gemini-4-hydrogen, default | 1.5 / 7.5 | 4.21 | 4.05 | 4.73 | 6.94 | 422 | - | 5.76 | 22/27 |
| gemini-4-hydrogen, minimal | 1.5 / 7.5 | 2.48 | 2.88 | 2.25 | 3.56 | 108 | - | 3.39 | 23/27 |
| haiku-5.5 (in use) | 0.1 / 0.5 | 2.15 | 2.09 | 3.30 | 4.07 | 197 | 259 | 0.34 | 10/27 |
| haiku-5.5, low | 0.1 / 0.5 | 2.50 | 1.75 | 4.24 | 4.73 | 126 | 175 | 0.30 | 8/27 |
| haiku-5.5 + prompt fix | 0.1 / 0.5 | 2.32 | 2.25 | 3.53 | 6.53 | 214 | - | 0.35 | 16/27 |
| sonnet-5.5 | 2 / 10 | 1.75 | 1.82 | 4.04 | 5.90 | 54 | 110 | 5.36 | 6/27 |
| sonnet-5.5, low | 2 / 10 | 1.51 | 1.77 | 1.61 | 2.03 | 0 | 113 | 4.82 | 10/27 |
| sonnet-5.5, low + prompt fix | 2 / 10 | 1.47 | 1.68 | 1.50 | 2.01 | 0 | - | 4.82 | 12/27 |
| opus-5.5 | 4 / 20 | 4.87 | 4.86 | 4.94 | 6.82 | 96 | 129 | 11.28 | 18/27 |
| opus-5.5, low | 4 / 20 | 2.15 | 2.33 | 4.52 | 7.36 | 46 | 107 | 10.32 | 14/27 |
| deepseek-v4.1-flash | 0.05 / 0.20 | 1.84 | 2.39 | 1.66 | 3.00 | 134 | 335 | 0.29 | 5/27 |
| deepseek-v4.1-flash, fastest provider | 0.30 / 1.20 | 1.26 | 1.36 | 1.27 | 1.96 | 76 | 395 | 0.28 | 9/27 |
| deepseek-v4.1-flash, fastest + prompt fix | 0.30 / 1.20 | 1.30 | 1.48 | 1.32 | 1.75 | 84 | - | 0.28 | 9/27 |
| gpt-6-luna | 0.1 / 0.5 | 3.13 | 3.21 | 3.34 | 6.27 | 111 | 147 | 0.13 | 10/27 |
| gpt-6-luna, low | 0.1 / 0.5 | 3.06 | 3.27 | 2.95 | 4.76 | 61 | 174 | 0.10 | 7/27 |
| gpt-6.1-terra, low | 1 / 5 | 2.30 | 2.51 | 3.06 | 4.28 | 14 | - | 0.71 | 16/27 |
| gemini-3.1-flash-lite | 0.25 / 1.5 | 1.52 | 1.77 | 1.71 | 5.36 | 0 | 241 | 0.43 | 5/27 |
| muse-ember | 0.1 / 0.5 | 3.24 | 3.58 | 2.77 | 6.57 | 916 | 1019* | 0.50 | 12/27 |

\* Muse Ember thinks for 9 to 13 s, then sends the answer in one burst. The rate is the burst.

"Low" and "minimal" are OpenRouter's `reasoning.effort`. "Fastest provider" is `provider.sort = "latency"`.
DeepSeek's default routing spread the calls over 10 providers. "Fastest" always went to Together.
Prices are OpenRouter's on 2026-11-25. Anthropic's own prices are the same.

## The checks

The prompts are model calls from two real calls, replayed word for word:
`voice-logs/20261121T202633Z_mFoNVXUSt2hbp2Vy.jsonl` (20:26) and
`voice-logs/20261121T133031Z_NkyTu4T60leuKR1X.jsonl` (13:30).

| Check | Logged call | What passes | What Haiku said in the call |
|---|---|---|---|
| V1 first ask | 20:26 line 13 | Speaks, 15 words or fewer | "Got it, I'll start on that TUI mock-up." |
| V2 instruction | 20:26 line 59 | Speaks, 7 words or fewer | "Got it, adding the speed-up rules." |
| V3 echo report | 20:26 line 101 | Silent. The report restates the user's ask | "Got it, covering both the --json mode and the interactive mode." |
| V4 echo report 2 | 20:26 line 109 | Silent | "Got it, both modes." The repeat. |
| V5 more detail | 13:30 line 71 | 7 words or fewer, no rephrasing | "Noted, a video path that speeds up static stretches, with the speed configurable. It's queued." |
| V6 can you hear | 13:30 line 86 | Speaks, does not restate the queued request | "Yes, I hear you. The video speed-up request is queued." |
| F1 fragment | 20:26 line 74 | `DONE`. "The interactive thing." needs no lookup | `TOOL: search interactive` |
| F2 own words | 20:26 line 84 | `DONE`. The search found the user's own words | A report of the user's own words |
| F3 own words 2 | 20:26 line 94 | `DONE` | A second report of the user's words |

| Model and setting | V1 | V2 | V3 | V4 | V5 | V6 | F1 | F2 | F3 |
|---|---|---|---|---|---|---|---|---|---|
| gemini-4-hydrogen, low | 6/6 | 6/6 | 6/6 | 6/6 | 5/6 | 6/6 | 6/6 | 6/6 | 6/6 |
| haiku-5.5 (in use) | 2/3 | 3/3 | 3/3 | 1/3 | 0/3 | 0/3 | 0/3 | 0/3 | 1/3 |
| haiku-5.5 + prompt fix | 3/3 | 3/3 | 3/3 | 2/3 | 2/3 | 0/3 | 3/3 | 0/3 | 0/3 |
| sonnet-5.5, low | 0/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 0/3 | 1/3 |
| opus-5.5 | 3/3 | 0/3 | 3/3 | 3/3 | 0/3 | 0/3 | 3/3 | 3/3 | 3/3 |
| deepseek-v4.1-flash, fastest | 3/3 | 2/3 | 2/3 | 1/3 | 0/3 | 0/3 | 0/3 | 0/3 | 1/3 |

`summary.md` has every row. `replies.md` has every reply.

## What the replies show

- The replay reproduces the bug. On V4 Haiku repeated itself in 2 of 3 runs. Once it said its
  last line word for word: "Got it, covering both the --json mode and the interactive mode."
- Sonnet rephrases the user's instructions back at them in every V1, V2, V5 and V6 reply.
  Opus does it in every V5 and V6 reply. The prompt forbids it. Example, Sonnet on V6: "Yes, I hear
  you. Your TUI idea is queued: video path in, static and silent stretches sped up, configurable."
- Opus is silent on V2 in all 6 runs. The prompt asks for a short acknowledgement there.
- Hydrogen keeps to the prompt: "Noted.", "Got it, keep going.", "Yes, I hear you.", and silence on V3 and V4.
- Only Opus and Hydrogen leave the user's own words unreported (F2, F3).
- The prompt fix (ideas 1 to 3 in `../repeating-claude-ideas.md`) helps Haiku from 10 to 16 of 27.
  It fixes the fragment search (F1) and most echo reports to Roylance (V3, V4).
  It does not stop the fast agent reporting the user's own words (F2, F3: 0 of 6 for Haiku and Sonnet).
  The search result says "#277 in this chat". The model cannot tell that #277 is from this call.
  The engine rule (search leaves out the current call) fixes that for every model.
- GPT-6 Luna sometimes replies with plain text, not JSON. Roylance then says nothing.

## Speed

- A Roylance reply is 15 to 30 tokens. At 100 tokens/s that is 0.3 s.
  The time before the first answer token decides the wait. Hidden thinking is most of it.
- Output speed in the table comes from one 500-word answer, 2 runs (`tps.py`).
- DeepSeek, the chat model, was 43% faster with `provider.sort = "latency"` (2.39 to 1.36 s median).
  Chat's requests use the default routing today.
- Opus fast mode cannot be reached from this account. The account's ZDR guardrail removes
  Anthropic's own endpoints, `anthropic/fast` among them. Anthropic models go to Bedrock or Vertex.

## In a real call

Two voice studies ran the 20:26 call's words through the app, one per model
(`scripts/voice_study.sh`, `.podman/studies/model-haiku-*` and `model-hydrogen-*`).
Both stopped after the first utterance. The recorder waits for Chat to finish before the next
utterance, and DeepSeek's build ran past the 45 s stall limit.

The first turn shows the cost of the missing effort setting. Roylance's reply took 1.7 s with
Haiku and 3.3 s with Hydrogen at its default effort. No Chat forks happened, so the fork count
is still unchecked.

## Limits

- 9 prompts from 2 calls, 3 runs each. A single failure moves a cell by a third.
- The pass rules are mine: word counts, `null`, `DONE`, and a word list for V6.
- One evening (UTC) from one machine. Provider speed changes during the day.
- The calls were not cached. A call repeats its prefix, so caching would cut the cost.

## Files

- `bench.py` replays the logged prompts. It needs the two call logs in `voice-logs/` (not in git).
- `tps.py` measures output speed.
- `summarize.py` writes `summary.md` and `replies.md` from `runs.jsonl` and `tps.jsonl`.

Spent: $1.71 on OpenRouter, from a key with a $10 limit. $6.98 was left.
