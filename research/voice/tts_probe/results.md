# OpenRouter speech endpoint probe (2026-12-05)

For `specs/voice/speech-output.md`. Script: `probe.py`. Raw rows: `results.jsonl`.
Samples (git-ignored): `audio/*.wav`.

## Model choice

`GET /api/v1/audio/speech/models` lists 45 models, and the account's guardrail allows
them. Prices are in `GET /api/v1/models?output_modalities=speech`.
The cheapest per character is `hexgrad/kokoro-82m`, at $0.99 per million characters.
Kokoro is also MindRoom's local speech model.

| Model | $ per M characters |
|---|---|
| hexgrad/kokoro-82m | 0.99 |
| canopylabs/orpheus-3b, sesame/csm-1b | 7 |
| mistralai/voxtral-mini-tts-3-0 | 13 |
| elevenlabs flash/turbo | 40 |

Gemini speech models charge per audio token. The cheapest one costs about 3 times as much as Kokoro for a 5 s snippet.

Cost: a 244-character snippet cost $0.00024 (`/api/v1/generation`). That is about the
price of one Haiku 5.5 call of Roylance's, and a call makes several of those per snippet.

## Results: Kokoro, voice `bf_emma`, `response_format: pcm`

Three runs of each. Texts are real Roylance lines of 50, 150 and 244 characters.

| Provider | First byte | Whole snippet | Audio for 50 / 150 / 244 chars |
|---|---|---|---|
| Together | 0.33–0.97 s, median 0.47 | 0.36–1.08 s | 3.3 / 7.9 / 13.7 s |
| DeepInfra | 0.43–0.59 s, median 0.49 | 0.85–1.27 s | 4.5 / 8.8 / 15.2 s |

- **Format.** `Content-Type: audio/pcm;rate=24000;channels=1`: 24 kHz mono 16-bit, no header.
  The rate is in the header, so the page can read it from there.
- **Chunking.** `Transfer-Encoding: chunked`. The first chunks hold a few seconds of
  audio. DeepInfra sends the rest about 0.4 s later. A whole snippet arrives
  10 or more times faster than it plays. Streaming saves little beyond the first byte.
- **Providers differ.** DeepInfra adds 0.27 s of silence at the start, against 0.05 s for Together.
  It also speaks about 10% slower. The `speed` parameter (0.25 to 4) can even them out.
  Pin one provider so the voice does not change during a call.
- **Word timestamps.** `timestamp_granularities: ["word"]` works on DeepInfra only. The
  response is then JSON: base64 audio, `media_type`, and `words` with start and end
  seconds. It is not streamed. Time to the whole response: 1.05–1.15 s (50 characters)
  and 1.38–1.43 s (244 characters). That is about 0.6 s more to the first word than streaming.
- `stream_format` takes only `"audio"` for Kokoro. There is no SSE option.

## Round trip through transcription

Each sample was transcribed by `mistralai/voxtral-mini-transcribe`, the planned
recogniser. Every word came back except one: DeepInfra's long sample gave "testy" for "test".
Speaking rate, from the first to the last loud sample:

| Provider | 50 / 150 / 244 characters |
|---|---|
| Together | 254 / 253 / 231 words a minute |
| DeepInfra | 194 / 235 / 211 words a minute |

mop's browser voice was tuned to about 195 words a minute (`SPEECH_RATE`). On
Together, Kokoro talks about 25% faster than that at `speed` 1.

The user chose a speed between the two providers. Together at `speed` 0.93 measured
238 / 242 / 220 words a minute (mean 233). Samples: `audio/*together-0.93*`.

## Not checked

- How the voice sounds to a person. Listen to `audio/*.wav`.
- Behaviour under load, and failure rates.
