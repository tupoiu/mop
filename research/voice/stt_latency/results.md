# Cascaded speech recognition: latency on OpenRouter

2026-11-21. `derisk.py`: Piper clips (en_US-amy-medium), each posted whole to
`POST /api/v1/audio/transcriptions`, 3 times. Time is from the start of the upload to
the transcript, on a kept-open connection from the dev VM.

| Model | 2.0 s clip | 5.5 s | 6.7 s | 13.0 s |
|---|---|---|---|---|
| openai/whisper-large-v3-turbo | 0.54 | 1.18 | 0.82 | 0.91 |
| openai/gpt-4o-mini-transcribe | 0.53 | 0.65 | 0.71 | 0.81 |
| deepgram/nova-3 | 0.60 | 0.92 | 0.61 | 0.50 |
| nvidia/parakeet-tdt-0.6b-v3 | 0.75 | 0.74 | 1.20 | 0.92 |
| qwen/qwen3-asr-0.6b | 0.54 | 0.49 | 0.75 | 1.65 |
| mistralai/voxtral-mini-transcribe | 0.31 | 0.37 | 0.53 | 0.96 |

Median seconds. The length of the clip changes the time little.

- Every model heard "args with dash dash JSON" right. Chrome heard "Argus with Jason".
- Names and an address came back as spoken. The account's guardrails did not redact
  them. Whisper turbo, gpt-4o-mini-transcribe and voxtral got "Priya Raman" right.
- Limit: Piper audio is clean. A real microphone in a room will be less accurate.
  The latency should be about the same.
