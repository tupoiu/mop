# Live voice mode

Read the intent (`roadmap/INTENT-interactive-voice-call.md`) before editing this spec.

Talk to mop and get a spoken answer in about a second, while the chat's own model works
on the full answer. Source: `roadmap/INTENT-interactive-voice-call.md` and ROADMAP,
"Responsive voice control". The engine was prototyped in `research/voice/roylance_mockup`.

## Behaviour

- `voice` under the composer starts a call in the open chat. The button, Escape, or a
  change of chat ends it. The button is hidden when the browser has no speech
  recognition (Firefox).
- The call starts with the chat's history: the newest text messages that fit 24,000
  characters, each cut to 2,000.
- When you stop speaking, three things start at the same time:
  - **Roylance**, the voice agent, decides what to say. It speaks in short lines.
  - A **fast text agent** looks for single facts with read-only tools, and reports them.
  - **Chat**, the slow agent, is one turn of the chat's own model on your exact words.
    The turn is stored and drawn like a typed message. It has the chat's normal tools.
- Chat's reply is the *complete* report. A summary agent (one fast call) writes a two
  or three sentence spoken summary of it, and Roylance says that summary. A short plain
  reply is spoken as it is.
- A typed message and a call's turns do not run at the same time. The later one waits.
- Space, or `interrupt` in the call panel, stops Roylance and opens the microphone.
  Roylance is told what you heard before the cut.
- `headphones` is ticked by default. The microphone stays open while Roylance speaks,
  and talking interrupts it. Untick it on speakers: the microphone would hear Roylance,
  so it is closed during speech, and Space interrupts.
- The call panel shows the state, the last line, the agents with the busy ones marked,
  the time to the first spoken word, and a log of the engine's events.
- An ally check-in does not stop the call. If it is not answered or muted in 2 minutes,
  the call ends with an error notice.
- The end of the call stops Chat's turn in progress. The part of the reply that was
  written is kept, as with Stop.

## The engine's rules

`app/voice/engine.py` owns every scheduling decision. `tests/test_voice_engine.py`
asserts each rule on a scripted call that runs on a virtual clock.

- **Eager start.** Text agents start on the utterance before Roylance asks for them.
- **Forks.** Roylance may delegate one lookup. The new fast agent is a fork of the
  latest fast agent, with its whole chat. An idle fast agent is reused.
- **Chat forks.** Each chat agent works on one task at a time, and its turn is never
  interrupted by new words. Words that arrive while every chat agent is busy wait until
  the user has been quiet 3 s. Then a fork (Chat2, Chat3) takes them all as one task,
  and Roylance is told. With 3 chat agents busy, the first to finish takes them.
  Forked turns run together in the same chat. Their rows interleave in the stored
  history, and the page draws each turn in its own bubbles.
  Prototype: the engine always forks. Deciding between a fork and waiting (for
  example by the reporter) is not built, and a fork is not told what Chat is doing.
- **Start notes.** Roylance's context gets a note when an agent starts on work. If no
  agent starts in 15 s, it gets a note that says so. It must not promise work that
  no agent started. A fast agent starts at once today, so this note is a safety net.
  The wait for a busy Chat has its own note and no alarm.
- **Debounce.** A report waits 0.2 s for others when Roylance is silent. When Roylance
  speaks, reports wait until 0.5 s before the speech ends, and at most 2 s. The batch
  becomes one snippet.
- **Report store.** Every report is filed and kept. A reporter runs beside the call.
  It hides a report that a later one covers. A report that never reached Roylance is
  then never shown. It also marks a report as wrong when a later one contradicts it.
  If Roylance saw the wrong report, it gets a note with the correction.
- **Complete reports.** A complete report waits up to 2 s for the reporter. Then the
  reports it supersedes leave Roylance's context and the complete report goes in,
  cut to 4,000 characters.
- **Chat reads the call.** During a call, Chat's turns get a `read_voice_call` tool. It
  returns what the user said, what Roylance said and where it was cut off, and the reports
  and notes Roylance got. Typed turns do not get it.
- **Queued lines.** Roylance sees a line that waits behind the current one as planned,
  not said. A new line replaces every line still waiting. Roylance is told to keep what
  still matters from them.
- **Barge-in.** The user's speech cancels the current snippet, the queued snippets and
  the reply being planned. Speech with no words (noise) lets Roylance carry on.
- **Lost speech.** Speech that gives no words and no end in 30 s is treated as noise.
  The server repeats its speech start every 10 s while it still hears speech.
- **Failures.** A failed model call ends that agent's task. The call goes on. The
  error is in the call log and the server log.

### Different from the mockup

- The mockup started a new slow agent for each utterance unless a complete report was
  held. Here the slow agent is the chat itself, so there is one, and every utterance
  goes to it. This keeps the stored chat in order.
- The mockup warmed a fork of Roylance for a complete report and swapped it in. Each
  fast call here is stateless, so there is nothing to warm. The context is rebuilt in place.
- The mockup forked the slow agent to write the spoken summary. Here the summary is one
  call of the fast model, with the reply and the last three spoken lines.
- Speech length was known from the rendered audio. Here it is estimated at 15
  characters a second until the browser says the speech ended.

## Models

| Agent | Model | Tools |
|---|---|---|
| Roylance, fast text agents, summary, reporter | `VOICE_FAST_MODEL` | Fast text agents: read-only commands |
| Chat | The chat's model | The chat's tools |

A fast call is `Backend.complete` with a system prompt: one request, no tools.
Roylance's prompt is `app/voice/roylance_system.md`. The other prompts are in
`app/voice/models.py`. Each fast call gets at most 24,000 characters of the agent's chat.

Fast text agents can only read (`app/voice/tools.py`): `search` over all stored chats,
`message` and `blocks`/`block` of this chat, and `fetch` of a public URL while Web Fetch
is on. A fast agent stops after 7 actions on one task.

"Read-only" has one limit. With Web Fetch on, a fast agent can search every stored chat
and also request a public URL. Text in a fetched page could tell it to put chat text
in a URL. Private addresses are refused. Keep Web Fetch off for a call that does not need it.

## Latency

The time from the end of your speech to Roylance's first word is one fast-model call.
It is logged (`voice first word`) and shown in the panel.

- `openrouter` with a small model: about a second.
- `claude_code`: 13 s in one measured call, because each fast call starts the CLI.
  Not tuned. Use `openrouter` for voice.

## Protocol

- `POST /api/sessions/{id}/voice` starts the call and returns its event stream.
  A second call on the same chat ends the first.
- `WS /api/voice/{call_id}/audio` takes the microphone (`speech-recognition.md`).
  When it closes, the call ends.
- `POST /api/voice/{call_id}/input` takes what the page did or said:
  `speech_start` (with the text heard of a cut snippet), `speech_abandoned`,
  `spoken` (a snippet ended), `hangup` (with why the page ended the call, for the logs).
  `utterance` is still accepted. Only tests send it.
- Stream events: `call`, `say`, `hearing` (the server heard speech start), `heard`
  (the transcript, or `lost`), `trace`, `latency`, `ended`, and the chat turn's events:
  `user_message`, then the same events a typed message streams.

## Privacy

Each utterance's audio goes to the transcription provider (`VOICE_STT_URL`) and is
saved under `voice-logs/{call}/`. Speech output (`speechSynthesis`) is local.

## Code

- `app/voice/engine.py`: the engine. `app/voice/reports.py`: the report store.
- `app/voice/models.py`: prompts and model adapters. `app/voice/tools.py`: read-only tools.
- `app/voice/call.py`: one call, wired to the chat and the browser.
- `app/voice_routes.py`: the routes, and the chat turn that is the slow agent.
- `frontend/voice.js`: the page's microphone, voice and call panel.

## Not built

- Server-side speech output: `speech-output.md`.
- The chat is not marked busy during Chat's turn. A typed message then gets "still answering".
- Chat's progress during a long turn. Roylance hears nothing from Chat until the reply ends.
- Hanging up should not cancel Chat's turn. A typed message's turn goes on when you leave the
  page. Today hanging up cancels it, and its reply is stored half-written. Deferred: the turn
  would have to outlive the call.
- A conversational mode and a prototyping mode, as the intent's follow-up describes.
- A wake word. Voice selection. Languages other than the browser's.
- Roylance's spoken lines are not stored. The stored chat holds your words and Chat's replies.
