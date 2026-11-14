# TODO

## Next

- **Duplicate reports from parallel fast agents.** Two fast agents cannot see each other's reports, so both report the same fact and Roylance is woken for nothing. Test whether a faster reporter fixes it: it must supersede a duplicate inside the debounce hold (0.2 s to 2 s). In the live run its reviews took 0.7 s to 4.7 s. A cheap rule in the store (same fact, already filed) is the alternative to try beside it.
- **Roylance's speech.** In the latest live run Roylance filled twice, repeated itself, and never said that the pipeline will not run. The run before the start notes did not fill twice. Run the call a few times to see whether the start notes cause it. Still open: the engine cannot replace a queued snippet when better information arrives. The scenario does not exercise the detailed-instruction rule or the 15 s note with a real model.

## Before it is a usable voice agent

- **Live audio in and out.** There is no microphone, speech-to-text, end-of-utterance detection or streaming playback. The user is a script.
- **Interruption detection from MindRoom.** Check whether its approach can be used here. `research/learning-from-mindroom-voice.md` section 5 records it: Silero VAD for turn detection and barge-in, a turn ends after 1.0 s of silence, and queued audio is dropped when the caller speaks. Not explored yet for this engine. The open problem that section names is keeping the mic open during speech without the agent hearing itself.
- **Real-time model calls.** The live scenario blocks on each call and replays its latency. Real use needs concurrent calls.
- **OpenRouter guardrails.** The account's guardrails rejected the requests ("PII detected (LOCATION)" and "prompt injection patterns"), so every model goes through the `claude` command at about 2 s a call. Debug the guardrail, then move Roylance and the reporter to a fast model through the OpenRouter backend in `live.py`.

## Decided, not to do now

- **Hot swap starvation** is not a problem.
- **No retries.** A failed model call ends the run. Add retries once the prototype works.
- **The five-file in-memory repo stays.** It is an advantage for refining the demo.

## Not verified

- No page has been opened in a real browser from this sandbox. The Playwright image does not fit on the root disk (2.6 GB free). The pages were run in jsdom: stepping, play, keys and the pace picker work with no errors. Audio playback and layout are not checked.
