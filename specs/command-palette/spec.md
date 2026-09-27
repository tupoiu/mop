# Command palette

A VSCode-style palette for quick actions. Opens with Ctrl+Shift+P.

## UI

- Ctrl+Shift+P (Cmd+Shift+P on Mac) toggles a modal. Firefox reserves Ctrl+Shift+P for a private window, so the shortcut does not reach the page there.
- The modal is a filter input over a command list.
- Typing filters by case-insensitive substring. Up/Down move the highlight. Enter runs it. Escape or a backdrop click closes.
- V1 commands:
  - New Chat
  - Toggle Web Search
  - Toggle Web Fetch
  - Toggle Offline: turns both off. If both are already off, it restores the defaults.
- Toggle labels show the current state and the next one, e.g. `Toggle Web Search (on -> off)`.
- The composer statusline shows web access: `web: search`, `web: search+fetch`, `web: fetch` or `offline`.

## State

Web access is per page load, held in memory. Defaults: search on, fetch off (the old hardcoded behaviour).
Not persisted: the SPA shell test requires empty browser storage.

## API

`POST /api/sessions/{id}/messages` takes optional `web_search: bool = true`, `web_fetch: bool = false`.
They flow to `Backend.stream(..., web=WebAccess(search, fetch))`.
`claude_code` adds `WebSearch` / `WebFetch` to `allowed_tools` accordingly.
`openrouter` is text-only and ignores it.
