# Roylance mockup

A standalone prototype of the voice engine in `roadmap/INTENT-interactive-voice-call.md`. It does not import the app.

The engine runs the "Does this repo have a voice pipeline?" call against scripted agents on a virtual clock. The build turns the trace into one HTML page with real speech audio. The page steps through the call like a debugger.

## Run

From `research/voice`:

```
uv run --no-project python -m roylance_mockup.show     # print the trace, no audio
uv run --no-project python -m roylance_mockup.build    # render speech, write dist/
uv run --no-project python -m roylance_mockup.build scenario_supersede
uv run --no-project --with pytest pytest roylance_mockup
```

`show` and `build` take a scenario module name. The default is `scenario`.

`build` downloads Piper and two voices (63 MB each) on first use. It writes two files to `dist/` for each scenario:

- `<slug>-standalone.html`: open this one in a browser.
- `<slug>.html`: the same page without the document wrapper, for publishing as an artifact.

## Scenarios

| Module | Page | What it adds |
|---|---|---|
| `scenario` | `roylance-call-debugger` | The call from the intent doc. |
| `scenario_supersede` | `roylance-report-store` | A reporter that supersedes reports in the store. |
| `scenario_live` | `roylance-live-models` | Real models for every agent. Needs the `claude` command. Runs once per Roylance pace, with a pace picker on the page. |

## Files

| File | Role |
|---|---|
| `vclock.py` | The virtual-time asyncio loop. |
| `engine.py` | The engine. All scheduling decisions are here. |
| `reports.py` | The report store. It keeps every report and what became of it. |
| `fakes.py` | Scripted models and reporter, in-memory repo tools, estimated speech lengths. |
| `scenario.py` | The fake repo, the scripts, the fake user. |
| `scenario_supersede.py` | The same call with a scripted reporter. |
| `scenario_live.py` | The same call with real models. |
| `live.py` | Real models behind the engine's protocols, and the recorder. |
| `recordings/` | Saved model responses and latencies. A rebuild replays them. |
| `roylance_system.md` | Roylance's system prompt in the live scenario, with worked examples. |
| `tts.py` | Speech clips from Piper. Roylance's base pace and the speedups to try. |
| `template.html` | The debugger page. |
| `test_engine.py` | The patterns from the intent doc, asserted on the trace. |

## What is scripted

The models are scripts. The voice model is a rule function. Each text model is a list of steps with fixed think times. The engine does not know this: it sees the `VoiceModel`, `TextModel`, `Reporter`, `Tools` and `Speaker` protocols only.

Speech length comes from the rendered audio. A different voice changes the timeline.

## Live models

`scenario_live` calls real models. A call blocks the event loop, so virtual time stands still. The call's real latency is then slept on the virtual clock.

A scenario with `PACED = True` runs once for each speedup in `tts.SPEEDUPS`. Speech length sets the engine's timing, so each pace gives a different call, and new model calls on the first build.

Every response is saved in `recordings/`. A run with the same prompts replays it. A change to a prompt, a rule or a speech length changes the prompts that follow, and those are called again.

No test covers the live scenario. A test would call the models whenever the prompts change.

`live.py` also has an OpenRouter backend. It is not used: the account's guardrails rejected the report text ("PII detected (LOCATION)" and "prompt injection patterns").

## Next

The intent doc suggests a longer conversation as version 2. That is a new `scenario.py`, not an engine change, unless the longer call shows a rule is wrong.
