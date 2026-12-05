# Speech output on the server

Read the intent (`roadmap/INTENT-interactive-voice-call.md`) before editing this spec.

Status: built (2026-12-05). This replaces the browser's `speechSynthesis` in live voice calls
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
| `VOICE_TTS_MODEL` | `hexgrad/kokoro-82m` | The cheapest. Easy to change. |
| `VOICE_TTS_VOICE` | `bf_emma` | |
| `VOICE_TTS_PROVIDER` | `together` | Pinned, so the voice does not change in a call. |
| `VOICE_TTS_SPEED` | `0.93` | About 230 words a minute on Together. |
| `VOICE_TTS_API_KEY` | `OPENROUTER_API_KEY` | |

The request asks for `response_format: "pcm"`, OpenRouter's default, and streams the body.
The sample rate is read from the response's `Content-Type` (`audio/pcm;rate=24000;channels=1`).

## Latency

The time to Roylance's first word adds the speech model's time to first audio byte.
The latency log records it for each snippet.

`research/voice/tts_probe/results.md`: Kokoro's first byte came after 0.33 to 0.97 s
(median 0.47 s), and a whole snippet in 1.3 s at most. A snippet arrives at least
10 times faster than it plays. It costs about $1 per million characters, about one Haiku call per snippet.

## Design

- **Speaker.** `ServerSpeaker` replaces `BrowserSpeaker` in `app/voice/call.py`. `say` opens
  the speech request and forwards the PCM chunks as they arrive. The snippet ends when the
  page reports `spoken`. If that report never comes, the snippet ends at its exact length
  plus 1 s.
- **Audio out.** The speech-recognition socket, `/api/voice/{call_id}/audio`, carries
  audio both ways. A snippet is a text message, `{"type": "say", snippet, text, rate, error}`,
  sent with its first audio, then binary messages: one byte of id length, the snippet id,
  then 16-bit PCM. A message with no PCM ends the snippet. All of it goes down one socket,
  so the announcement always comes before its audio. The event stream no longer carries `say`.
- **Playback.** Each PCM piece becomes an `AudioBuffer`, scheduled right after the one
  before, in the audio context made in the call button's tap. A cut stops every scheduled
  piece. The page posts `spoken` when the last piece of a finished snippet has played, and
  `speech_start` with the text up to the playback position when the user cuts in.
- **Failure.** A request that failed before any audio is tried once more. Audio already sent
  is never sent again. A snippet with no audio is announced with `rate: null` and the error.
- **Cancel.** On `speech_start` the engine cancels the speech task. The HTTP request to the
  speech endpoint is closed, so no more of it is paid for.
- **Echo.** The output goes through the page's own audio graph, so `getUserMedia`'s echo
  cancellation can remove it. Barge-in on speakers might then work. Test it.
- **Logs.** The call log records the speech model, the time to first audio, and the audio
  length for each snippet (`speech` records). The audio is not saved. The text and model are enough to make it again.
- **One path.** `speechSynthesis`, `speakable()`'s stall timer and the iOS unlock utterance
  are removed. `speakable()` stays: the speech model is given words, not Markdown.

Code: `app/voice/speak.py` (the speech client), `ServerSpeaker` in `app/voice/call.py`, the
socket in `app/voice_routes.py`, and `frontend/voice.js`.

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

- **Voice quality.** Every word of the probe's samples survived a round trip through
  transcription. The speed is the user's choice: halfway between Together (246 words a
  minute at `speed` 1) and DeepInfra (213). `speed` 0.93 measured 233.
- **A better voice.** The user found Kokoro's intonation "a little weird" (2026-12-05).
  Kokoro stays for now. The search for a better model is shelved.
- **Exact cut position.** Kokoro on DeepInfra returns word timestamps, but only as one
  JSON response, about 0.6 s later than the first streamed byte. Proportional position is used
  until a cut-off sentence shows that it matters.
- **Privacy.** Roylance's words go to the speech provider, as the user's words go to the
  transcription provider.
