# Pluggable model backends

## Problem

The app is welded to the Claude Code CLI: `agent.py` calls the SDK's `query()`
directly and `ally.py` does the same for its side-model call. There is no way
to run the app against another provider.

## Behaviour

Two backends, selected globally at startup by `AGENT_BACKEND`:

- `claude_code` (default) — unchanged behaviour: Claude Code CLI via the agent
  SDK, local MCP tools, `WebSearch`, session resume via `sdk_session_id`.
- `openrouter` — **text only**. Streams chat completions from the OpenRouter
  API. No tool use: `tool_call` / `tool_result` events never appear for these
  sessions. Conversation state is not server-side, so each turn replays the
  stored transcript.

The SSE event contract is identical for both; the frontend is untouched.

## Design

`app/backends/` owns provider specifics. Backends speak a small normalised
event vocabulary (`base.py`):

| Event | Meaning |
|---|---|
| `Delta` | a streamed text fragment |
| `AssistantText` | a complete assistant text block, to persist |
| `ToolCall` / `ToolResult` | tool activity (claude_code only) |
| `Completed` | end of turn: provider session id, usage, error flag |

`agent.stream_turn` keeps all shared concerns — persistence, ally metrics and
summary, session bookkeeping, error handling — and delegates only the model
call. A backend also exposes `complete()`, the single non-streaming call
`ally.analyze` uses, so the side-model follows the selected provider too.

`get_backend(settings)` resolves the name to an instance.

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
to the same event sequence (minus tools).
