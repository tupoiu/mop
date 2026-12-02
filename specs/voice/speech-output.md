# Speech output on the server

Read the intent (`roadmap/INTENT-interactive-voice-call.md`) before editing this spec.

Status: not built. This replaces the browser's `speechSynthesis` in live voice calls
(`specs/voice/spec.md`). It goes with server-side speech recognition
(`speech-recognition.md`) and uses its audio WebSocket. MindRoom's `cascaded` mode does
the same: the agent's text goes to a speech endpoint, and the audio is streamed to the client.

## Why

`speechSynthesis` behaves differently in each browser, and headless tests cannot show it:

- 2026-12-01 21:09, iPhone Safari: no snippet was heard. Safari ignores `speak()` until the
  page speaks inside a tap. The call's speech arrives later, from the stream.
- 2026-12-01 20:00 and 2026-11-22: the browser never reported the end of a snippet. The
  server waited out its guess each time.
- The server guesses each snippet's length (19 characters a second). When the user cuts
  Roylance off, what they heard is a guess too.

## Behaviour

- Roylance's snippets are spoken by a speech model on the server. The page plays the audio.
- The first audio plays while the rest is still arriving.
- The server knows each snippet's exact length from its audio.
- When the user starts to speak, the page stops playing at once and drops the audio it has
  queued. The server stops sending that snippet.
- What the user heard of a cut snippet is the text up to the playback position, in
  proportion to the snippet's length.
- Speech works in any browser that has `AudioContext`, iOS Safari included. The page
  starts the audio context inside the tap on the call button.
- A failed speech request is tried again once. Then the snippet is shown as a caption
  only, the panel shows the error, and the call goes on.

## Settings

| Variable | Default | |
|---|---|---|
| `VOICE_TTS_URL` | `{OPENROUTER_BASE_URL}/audio/speech` | Any OpenAI-compatible speech endpoint. |
| `VOICE_TTS_MODEL` | `mistralai/voxtral-mini-tts-2603` | To be chosen by the de-risk. |
| `VOICE_TTS_VOICE` | the model's default | |
| `VOICE_TTS_API_KEY` | `OPENROUTER_API_KEY` | |

The request asks for `response_format: "pcm"`, OpenRouter's default, and streams the body.

## Latency

The time to Roylance's first word adds the speech model's time to first audio byte.
The latency log records it for each snippet.

## Design

- **Speaker.** `ServerSpeaker` replaces `BrowserSpeaker` in `app/voice/call.py`. `say` opens
  the speech request and forwards the PCM chunks as they arrive. The snippet ends when the
  page reports `spoken`. If that report never comes, the snippet ends at its exact length
  plus 1 s.
- **Audio out.** The speech-recognition socket, `/api/voice/{call_id}/audio`, carries
  audio both ways. Each server message is a binary frame with a short header (snippet id,
  sequence number) and PCM. `say` frames on the event stream still carry the text, for the
  caption and the log.
- **Playback.** An `AudioWorklet` plays a queue of PCM chunks and reports the playback
  position. `cut` empties the queue. The page posts `spoken` when the queue of a finished
  snippet runs dry, and `speech_start` with the playback position when the user cuts in.
- **Cancel.** On `speech_start` the engine cancels the speech task. The HTTP request to the
  speech endpoint is closed, so no more of it is paid for.
- **Echo.** The output goes through the page's own audio graph, so `getUserMedia`'s echo
  cancellation can remove it. Barge-in on speakers might then work. Test it.
- **Logs.** The call log records the speech model, the time to first byte, and the audio
  length for each snippet. The audio is not saved. The text and model are enough to make it again.
- **One path.** `speechSynthesis`, `speakable()`'s stall timer and the iOS unlock utterance
  are removed. `speakable()` stays: the speech model is given words, not Markdown.

Code: `app/voice/speak.py` (the speech client), `ServerSpeaker` in `app/voice/call.py`, the
socket in `app/voice_routes.py`, `frontend/voice.js` and a worklet in `frontend/voice-play.js`.

## Tests

- Speaker, with a fake speech endpoint that streams chunks: the chunks reach the socket in
  order; the snippet ends on `spoken`; with no `spoken`, it ends at its length plus 1 s.
- Cancel: `speech_start` during a snippet closes the speech request and sends no more frames.
- Failure: an endpoint that fails twice gives a caption-only snippet and an error in the
  panel, and the call goes on.
- Cut position: a cut halfway through a snippet reports about half its text as heard.
- Browser: frames from a fake endpoint are played, `spoken` is posted when they run out,
  and a cut empties the queue.

## Open

- **Which model.** Measure time to first byte and voice quality on OpenRouter's speech
  models (`GET /api/v1/audio/speech/models`), as `research/voice/stt_latency/` did for
  transcription.
- **PCM sample rate.** OpenRouter's docs do not state it. OpenAI's is 24 kHz. Read it from
  the de-risk, or ask for `wav` where the model supports it.
- **Chunked delivery.** OpenRouter says it streams the audio bytes. Check that the first
  chunk arrives before the whole snippet is made.
- **Privacy.** Roylance's words go to the speech provider, as the user's words go to the
  transcription provider.
