# HTML blocks

The agent writes a self-contained HTML page. It runs inline in the chat and has a permalink.
This is the prototype step toward contraptions (ROADMAP, "Sandboxed building of HTML blocks
and contraptions"). It proves storage, versions, embedding and sharing. Blocks have no backend.

## Behaviour

- The agent calls a tool to create a block. The block appears in the chat as a live frame.
- The agent can update a block. Each update is a new version. Old versions stay reachable.
- Every block has a permalink: `/b/{id}` (latest) and `/b/{id}/v/{n}` (one version).
- Every version is also written to disk as a gzip file, outside the database.
- A chat sees its own blocks. It sees another chat's block only after the user allows it.
- `claude_code` backend only. `openrouter` has no tools, so it has no blocks.

## Safety model

A block is untrusted code. It must not reach mop's API, the user's other tabs or the network.

Block responses (`/b/...`) carry this header and nothing weaker:

```
Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals allow-pointer-lock;
  default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline';
  img-src data: blob:; media-src data: blob:; font-src data:; connect-src 'none';
  form-action 'none'; base-uri 'none'; frame-ancestors 'self'
```

- `sandbox` without `allow-same-origin` gives the page an opaque origin, also when the
  permalink is opened as a top-level tab. It cannot read mop's storage or call `/api/*` as mop.
- `connect-src 'none'` and `default-src 'none'` block fetch, XHR, WebSocket and all remote
  scripts, styles, images and fonts. A block is one file with everything inline.
- No `allow-top-navigation` and no `allow-popups`: a block cannot navigate the mop tab or open windows.
- The inline `<iframe>` also sets `sandbox="allow-scripts allow-forms allow-modals allow-pointer-lock"`.
  The header is the guarantee. The attribute is a second layer.
- Block responses skip the app-wide `X-Frame-Options: DENY`. `frame-ancestors 'self'` replaces it.
  Every other route keeps `DENY`.
- Also send `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `Cache-Control: no-store` on `/b/{id}` and `immutable` caching on `/b/{id}/v/{n}`.

### Navigation

A frame's own CSP cannot stop the frame from navigating itself (`location = "https://…?" + data`).
The policy of the page that embeds it can. So block HTML only ever loads inside a frame on a
page mop controls:

- mop's own pages send `frame-src 'self'` (part of the app-wide CSP in `app/main.py`).
  The browser applies it to every navigation inside the block's frame.
- `/b/...` answers by request type. An `<iframe>` (`Sec-Fetch-Dest: iframe`) gets the block HTML.
  Anything else, such as a tab, gets the viewer: a script-free mop page that frames the same URL.
- Browsers send no `Sec-Fetch-Dest` on plain-HTTP origins other than localhost. There the
  `?frame=1` marker decides, and a tab opened on that URL is not protected. Serve mop over HTTPS.

Verified in Chromium by `tests_e2e/test_real_app.py`, with a negative control.

A block can still burn CPU. The frontend loads frames lazily and gives each one a Stop button.
On a low-spec device (`navigator.deviceMemory < 4` or `hardwareConcurrency < 4`) a frame
does not start until the user presses Run.

## Storage

Same SQLite database. HTML is zlib-compressed.

```
blocks(id TEXT PK, title TEXT NOT NULL, session_id TEXT NULL -> sessions ON DELETE SET NULL,
       starred INTEGER NOT NULL DEFAULT 0, created_at, updated_at)
block_versions(block_id -> blocks ON DELETE CASCADE, version INTEGER, html_z BLOB NOT NULL,
               created_at, PRIMARY KEY (block_id, version))
block_grants(session_id -> sessions ON DELETE CASCADE, block_id -> blocks ON DELETE CASCADE,
             created_at, PRIMARY KEY (session_id, block_id))
```

- `id` is 12 lowercase hex chars. Versions count from 1.
- Limits: HTML up to 512 KB per version, title up to 120 chars. Over the limit is a tool error.
- Backup: each version is also written to `{BLOCKS_BACKUP_DIR}/{id}/v{n}.html.gz`.
  Each write also refreshes `{id}/meta.json` (`id`, `title`, `session_id`, `created_at`,
  `updated_at`), because the gzip file has no title. `BLOCKS_BACKUP_DIR` defaults to `./block-backups` (gitignored). A failed backup write is
  logged and does not fail the tool call. `scripts/restore_blocks.py` rebuilds the tables from the directory.

## Tools

Block tools need the calling session. Tool modules may export, next to the static `TOOLS` list:

```python
def build_tools(ctx: ToolContext) -> list[SdkMcpTool[Any]]: ...
```

`ToolContext` carries `db_path`, `session_id` and `blocks_backup_dir`. The `claude_code`
backend builds the MCP server once per turn from the static tools plus the context-bound ones.

| Tool | Does |
|---|---|
| `create_html_block(title, html)` | Stores version 1, owned by this session. |
| `update_html_block(block_id, html, title?)` | Adds a version. Only for a block this session owns or was granted. |
| `list_html_blocks()` | Metadata of this session's blocks, granted blocks, and other blocks that are starred or among the 10 most recent. Never returns HTML. Each row has `visible: bool`. |
| `read_html_block(block_id)` | Returns the latest HTML if the block is visible to this session. Otherwise returns an access request (below). |

Tool results are JSON text, so the frontend can render them without new event kinds:

- create / update: `{"mop_block": {"id", "version", "title", "url"}}`
- read without a grant: `{"mop_block_request": {"id", "title"}, "message": "Not visible to this chat. Ask the user to press Allow."}`

## API

- `GET /b/{id}`, `GET /b/{id}/v/{n}`: the block HTML for a frame, the viewer page for a tab
  (see Navigation). 404 when missing.
- `GET /api/blocks`: all blocks, newest first: `id, title, session_id, starred, version, created_at, updated_at`.
- `GET /api/blocks/{id}`: one block plus its version list.
- `PUT /api/blocks/{id}/star` with `{"starred": bool}`.
- `GET /api/sessions/{sid}/grants`: `{"block_ids": [...]}`, the blocks granted to the chat. 404 for an unknown chat.
- `PUT /api/sessions/{sid}/grants/{block_id}`: allow the chat to see the block. Idempotent.
- `DELETE /api/sessions/{sid}/grants/{block_id}`: revoke.

## Frontend

- A `tool_result` whose output parses as JSON with a `mop_block` key renders as a block card:
  title, version, a sandboxed frame, and Open / Reload / Stop / Star controls. Live and from history.
- A `tool_result` with `mop_block_request` renders an "Allow this chat to see {title}" button.
  Pressing it calls the grant route and puts "Allowed: {title}." in the composer.
- The palette lists all blocks in `#` mode and opens the permalink (`specs/command-palette/spec.md`).

## Demo data

`scripts/seed_demo_blocks.py` inserts two chats with blocks into the database. It makes no model calls.

## Not in V1

- Contraptions with a backend or a container.
- Blocks on the `openrouter` backend.
- Diffing versions, deleting blocks from the UI.
