# Model statusline

Show which model is answering, unobtrusively.

## Backend

`Backend.get_model(settings) -> str` returns the model id this backend would use
for a chat turn. `claude_code` returns `ANTHROPIC_MODEL`, or `"CLI default"` when
unset (the SDK picks). `openrouter` returns `OPENROUTER_MODEL`.

## API

`GET /api/model` -> `{"backend": str, "model": str, "ally_model": str}`.
`ally_model` is `settings.ally_summary_model` — the side-model behind the Ally panel.

## UI

- A tiny statusline under the composer: `<backend> · <model>`, light grey.
- The Ally panel header carries its own model in the same light grey.

Both are static per-process, fetched once on load.

## Token use

After a turn ends, the statusline also shows that turn's tokens, from the `done` event's
`usage`: `3.2k in / 410 out`, and the cost when the backend reports one (OpenRouter).
Input counts cached tokens too. It is cleared when the user opens another chat.
It is the last turn only. Nothing is stored or summed.
