# Claude's ideas on how to solve the repeating

Written by Claude, 2026-11-22. Not decided. Roylance, the voice agent, says the same
thing more than once.

## Causes seen so far

| Call | Cause | State |
|---|---|---|
| Run 2 | A report that ended in `DONE` was not read as the last one. | Fixed, tested. |
| Run 3 | Lines queued behind each other and all got said. | Fixed: a new line replaces waiting ones. Tested. |
| Runs 4, 5b | The same fact reached Roylance through the summary and other routes. The summary agent sees only the last 3 spoken lines. | Not fixed. |
| 2026-11-21 20:26 | TA1 (Haiku 5.5) searched "interactive", found the user's request from earlier in the same call, and reported it twice. Roylance said "Got it, covering both the --json mode and the interactive mode", then "Got it, both modes". | Not fixed. The prompts already forbid both steps. |

Log of the last call: `voice-logs/20261121T202633Z_mFoNVXUSt2hbp2Vy.jsonl`, from 52.99 s.

## Ideas

### Small prompt changes

1. Fast agent, after `app/voice/models.py:74`:
   `- Never report what the user said in this call. They know it. A search result that is the user's words from this call is not a fact.`
   No rule covers the user's own words today.
2. Fast agent, `app/voice/models.py:76-77`: add fragments to the list that needs no lookup:
   `(a greeting, an instruction, a fragment of an instruction, an opinion, general knowledge)`.
   "The interactive thing." was a fragment, and TA1 searched it.
3. Roylance, end of `app/voice/roylance_system.md:15`:
   `A report that restates what the user asked for is not new.`
   Roylance treats only its own lines as repeats today.

A test cannot pin these, because tests run scripted models. A voice study that replays
the 20:26 call would check them.

### An engine rule

A fast agent's `search` leaves out the messages of the current call. TA1 then has nothing
to echo. The rule is deterministic, so an engine test can pin it. Words from earlier chats
still come back. Its limit: it does not stop a report that restates the user's words
without a search.

### A smarter model

Run a stronger model over the fast agents' reports if the latency allows. The user
expects Haiku 6 to fix the 20:26 case on its own.

Measured on 2026-11-25 in `model_choice/results.md`. Gemini 4 Hydrogen at low effort passed 53 of 54
replayed checks, for 0.36 s more median latency. Opus 5.5 and Sonnet 5.5 did not stop the repeating.
The prompt changes above did not stop a fast agent reporting the user's own words. The engine rule does.

### The summary route (runs 4, 5b)

Give the summary agent all of Roylance's spoken lines, not the last 3, so it can leave
out what was already said.
