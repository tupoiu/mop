# Speech recognition on the server

Read the intent (`roadmap/INTENT-interactive-voice-call.md`) before editing this spec.

Status: built (2026-12-05). This replaces Chrome's `SpeechRecognition` in live voice calls
(`specs/voice/spec.md`). It follows MindRoom's `cascaded` mode: a voice-activity detector
on the server, then one transcription request for each utterance.

## Why

In the call of 2026-11-21 20:26 (`voice-logs/20261121T202633Z_mFoNVXUSt2hbp2Vy.jsonl`),
Chrome:

- heard "args with --json" as "an Argus with Jason like dash dash Jason".
- heard nothing for 75 s, then failed with a network error three times. The call ended,
  and the end cancelled three Chat turns that had run for 140 to 172 s.

Chrome also sends the audio to Google, and Firefox has no `SpeechRecognition`.

## Behaviour

- The page records the microphone and streams the audio to the server for the whole call.
- The server finds speech with a voice-activity detector (VAD). Speech starts after
  0.25 s of speech. The utterance ends after 1.0 s of silence.
- When speech starts, the server tells the page. The page stops Roylance's voice and
  posts `speech_start` with what the user heard of the snippet, as it does today.
- When the utterance ends, the server sends its audio to a transcription endpoint in one
  request. The text goes to the engine as an utterance. No text is `speech_abandoned`.
- The page shows "hearing" while the user speaks, and the transcript when it arrives.
  It shows no words before that. Chrome showed words as they were heard.
- Headphones off: the page sends no audio while Roylance speaks. Today the microphone
  is closed then. The effect is the same.
- A failed transcription does not end the call. It is tried again once. Then Roylance
  gets a note that the user's words were lost, and says so.
- The call ends when the audio stream closes. The reason is logged, as it is today.
- Any browser with `getUserMedia` and `AudioWorklet` works, Firefox included.

A change from today: Roylance's voice stops at 0.25 s of speech, before any words are
known. A cough can stop it. The engine still treats speech with no words as noise and
keeps its plan, but the stopped snippet is not said again.

## Settings

| Variable | Default | |
|---|---|---|
| `VOICE_STT_URL` | `{OPENROUTER_BASE_URL}/audio/transcriptions` | Any OpenAI-compatible transcription endpoint. |
| `VOICE_STT_MODEL` | `mistralai/voxtral-mini-transcribe` | The fastest in the de-risk. |
| `VOICE_STT_API_KEY` | `OPENROUTER_API_KEY` | |
| `VOICE_END_SILENCE` | `1.0` | Seconds of silence that end an utterance. |
| `VOICE_AUDIO_MAX_MB` | `500` | The most saved utterance audio. The oldest goes first. `0` saves none. |

With no key, a call does not start. The page shows the error.

## Latency

`research/voice/stt_latency/results.md`: one request took 0.3 to 1.0 s (median) for
voxtral-mini, for clips of 2 to 13 s. The time to Roylance's first word is then
`VOICE_END_SILENCE` + the transcription + one fast-model call. The latency log adds the
transcription time.

## Design

- **Audio in.** A WebSocket, `/api/voice/{call_id}/audio`. Each binary message is one
  32 ms frame: 512 samples of 16 kHz mono 16-bit PCM, the frame size of Silero VAD.
  An `AudioWorklet` resamples the microphone. `getUserMedia` asks for echo cancellation,
  noise suppression and automatic gain.
- **Frames out.** The call's event stream gets `hearing` (speech started) and `heard`
  (the transcript).
- **VAD.** Silero VAD v6, an ONNX model of 2 MB (MIT licence), on `onnxruntime`.
- **Segmenter.** A state machine from VAD scores to "start" and "end with audio". It has no
  model, so a test can drive it with scripted scores. It keeps 0.3 s of audio before the
  start so the first word is not cut. An utterance ends at 5 minutes as if silence came.
- **Transcriber.** A protocol: WAV bytes in, text out. The implementation is one
  multipart `POST` with `httpx`. Tests use a fake.
- **Logs.** Each utterance's audio is saved as `voice-logs/{call}/{n}.wav`. The call log
  records the transcript, the model, the audio length and the transcription time.
  The audio is for finding why a word was misheard, for trying other models on real
  speech, and for test fixtures.
- **Audio cap.** When the saved audio is over `VOICE_AUDIO_MAX_MB` (500), the oldest
  clips are deleted until it is under. The call logs are kept. `0` saves no audio.
  Speech is about 32 KB a second, so 500 MB is about 4 hours of speech.
- **One path.** Chrome's recogniser is removed.
- **Space.** Space or the interrupt button cuts Roylance off. If the server hears no
  speech within 5 s, the page posts `speech_abandoned` and Roylance may carry on.

Code: `app/voice/listen.py` (VAD and segmenter), `app/voice/transcribe.py`, the socket in
`app/voice_routes.py`, `frontend/voice.js` and a worklet in `frontend/voice-capture.js`.

New dependency: `onnxruntime` (74 MB installed). It needs `numpy` and takes its input as
numpy arrays. Our code imports `numpy` too, to turn the 16-bit frames into the floats
Silero takes, so `numpy` is also declared. `/workspace` has 430 MB free, less than the
audio cap, so free disk space first.

## Tests

- Segmenter, on scripted scores: the start after 0.25 s; the end after 1.0 s of silence;
  a 0.8 s pause does not split; the pre-roll is kept; the 5-minute cut.
- VAD on real audio, no network: the de-risk Piper clips with silence between them give
  one utterance for each clip.
- Routes, with a fake transcriber: frames on the socket give `hearing`, then an utterance
  in the engine. Empty text gives `speech_abandoned`. A transcriber that fails twice
  gives the note, and the call goes on.
- Audio cap: with a small cap, a new clip deletes the oldest clips until the total is
  under it. The call logs stay. A cap of `0` saves nothing.
- Browser: Chromium with `--use-file-for-fake-audio-capture` plays a WAV into the
  microphone. The transcript of the fake transcriber reaches the engine.

## Open

- **Split thoughts.** In the 20:26 call the user paused 1.4 to 3.2 s inside one instruction.
  No silence setting joins those without slowing every reply. Server recognition does not
  fix this. Each piece got a "Got it" and a fast agent, and one piece got a fork. That is
  the engine's problem, and Chat's 3 s fork wait already joins the pieces for Chat.
- **Words while speaking.** No interim words in the caption. A streaming model could add them.
- **Barge-in on speakers.** Try it with echo cancellation once this works.
