# Pluggable model backends

## Problem

The app is welded to the Claude Code CLI: `agent.py` calls the SDK's `query()`
directly and `ally.py` does the same for its side-model call. There is no way
to run the app against another provider.

## Behaviour

Two backends, selected globally at startup by `AGENT_BACKEND`:

- `claude_code` (default) — unchanged behaviour: Claude Code CLI via the agent
  SDK, local MCP tools, `WebSearch`, session resume via `sdk_session_id`.
- `openrouter` — streams chat completions from the OpenRouter API. The local
  tools are offered as function definitions and run in-process (see Tool use).
  No web search. Conversation state is not server-side, so each turn replays
  the stored transcript.

The SSE event contract is identical for both; the frontend is untouched.

## Design

`app/backends/` owns provider specifics. Backends speak a small normalised
event vocabulary (`base.py`):

| Event | Meaning |
|---|---|
| `Delta` | a streamed text fragment |
| `AssistantText` | a complete assistant text block, to persist |
| `ToolCall` / `ToolResult` | tool activity |
| `Completed` | end of turn: provider session id, usage, error flag |

`agent.stream_turn` keeps all shared concerns — persistence, ally metrics and
summary, session bookkeeping, error handling — and delegates only the model
call. A backend also exposes `complete()`, the single non-streaming call
`ally.analyze` uses, so the side-model follows the selected provider too.

`get_backend(settings)` resolves the name to an instance.

## Tool use on `openrouter`

`app/tools/_openai.py` turns the per-turn tool set (static tools plus every
module's `build_tools(ctx)`, the same set `claude_code` gets) into OpenAI-style
function definitions. Function names are the qualified `mcp__local__<name>`,
so stored rows match `claude_code`'s. `call(name, arguments_json)` never raises:
bad JSON, an unknown tool, a validation error or a handler exception come back
as an error result. A tool needs a JSON Schema input (`pydantic_tool` gives one).

The call loop in `OpenRouterBackend.stream`:

- Each request sends `tools` and streams. Text goes out as `Delta`s.
- `delta.tool_calls` fragments are joined by `index`. The id and name arrive
  once. `arguments` arrive in pieces and are concatenated.
- A round that ends with calls yields `AssistantText` for its text, a `ToolCall`
  per call, then runs each call and yields a `ToolResult`. The assistant
  message and one `tool` message per result are appended and the API is called
  again. A round without calls ends the turn.
- At most 8 tool rounds per turn. If the model still calls tools, the calls are
  not run, a warning is logged and the turn ends with a final `AssistantText`
  that names the limit.
- `usage` is summed field-wise across rounds. `Completed.session_id` is the
  last completion id.

History replay (`build_messages`, a pure function):

- An assistant message with `tool_calls` (carrying the assistant text just
  before it as `content`) is followed by one `tool` message per call id.
- A call without a result, or a result without a call, is dropped. `error`
  rows are dropped. The 60-message cap never splits a call from its result.
- Replay only: a string argument over 2,000 characters becomes
  `"[<n> characters omitted from history]"`; a result over 4,000 characters is
  cut and marked `[truncated in history]`. Use `read_html_block` to get HTML back.
- A request without `tools` replays text rows only.

Models without tool support: if the first request of a turn gets a 400 or 404
whose body mentions "tool", the request is retried once without tools. A
warning is logged and the model slug is remembered for the process lifetime,
so later turns skip tools silently.

`web` flags are ignored on this backend. `complete()` (the ally side-model) is
tool-free.

## Per-chat model

A chat can run on its own model. The backend stays global.

- `sessions.model` holds the model id, or NULL for the backend's configured default.
  A database from before the column gets it at startup (`ALTER TABLE … ADD COLUMN`).
- `PATCH /api/sessions/{id}` takes an optional `model`. An empty string clears it.
  Ids are 200 characters at most, from letters, digits and `. _ : / @ + -`.
- The turn runs on `backend.with_model(settings, model)`: a copy of the settings whose chat
  model is replaced. Everything downstream sees it, the marked question included.
  The ally side model does not change.
- The id is not checked against the provider. A wrong id fails the next turn with the
  provider's own error.
- `MODEL_CHOICES` (comma-separated) is the picker's shortlist. `GET /api/model` returns it
  as `model_choices`. The palette command and the statusline are in
  `specs/command-palette/spec.md`.

## Configuration

| Variable | Default | Notes |
|---|---|---|
| `AGENT_BACKEND` | `claude_code` | `claude_code` or `openrouter`; unknown values raise at startup |
| `OPENROUTER_API_KEY` | — | Required when `AGENT_BACKEND=openrouter` |
| `OPENROUTER_MODEL` | `anthropic/claude-sonnet-4.5` | Model slug |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | |

`ANTHROPIC_API_KEY` is required only by the `claude_code` backend. The ally
summary model defaults per backend (`claude-haiku-4-5-20251001` /
`anthropic/claude-haiku-4.5`).

## Verification

`uv run poe test` — backend unit tests cover the OpenRouter SSE parser, its
history replay, error propagation, and that both backends drive `stream_turn`
to the same event sequence. `tests/test_openai_tools.py` and
`tests/test_openrouter_tools.py` cover the function definitions, the call loop,
replay of tool rows and the no-tool-support fallback.
`tests_e2e/test_real_app.py` makes a block through the loop in Chromium.
