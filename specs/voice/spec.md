# Voice mode (prototype)

Speak a message, hear the start of the reply, keep talking. Source: ROADMAP, "Responsive
voice control". This is a prototype: it runs in the browser only and adds no server code.

## Behaviour

- `voice` under the composer turns voice mode on. Escape or the button turns it off.
  The button is hidden when the browser has no speech recognition (Firefox).
- On: the microphone opens. Interim words show in the composer. When the speaker pauses,
  the text is sent as a normal message, in the open chat, with that chat's history.
- The reply streams to the screen as always. Only the quick answer is spoken: the first
  3 sentences, each as soon as it is complete. Markdown marks and code blocks are not read.
- When the speech ends, the microphone opens again. The loop is hands-free.
- The microphone is closed while the reply is spoken, so mop does not hear itself.

## Latency

Time to the first spoken word is the model's time to its first full sentence.

- `openrouter` with a fast model: about a second.
- `claude_code`: several seconds, because each turn starts the CLI.

The roadmap's idea of a separate fast thread for the quick answer is the fix for a slow
main model. It needs a streaming side-model call that does not start the CLI. Not built.

## Privacy

Chrome's `SpeechRecognition` sends the audio to Google for recognition. Speech output
(`speechSynthesis`) is local. A local recogniser would need a server-side model.

## Code

`frontend/voice.js`. `frontend/stream.js` announces reply text and the end of a turn as
DOM events (`mop:assistant-text`, `mop:turn-end`); voice mode listens to them.

## Not in the prototype

- A quick-answer model separate from the main model.
- Interrupting the spoken reply by talking.
- A wake word. Voice selection. Languages other than the browser's.
- "Make a version of that in your container": needs contraptions.
