# Mobile sidebar drawer

## Problem

At phone widths the fixed 260px sidebar eats most of the screen, leaving the
conversation pane too narrow to read.

## Behaviour

At viewports **≤ 700px**:

- The layout collapses to a single column; the conversation gets the full width.
- The sidebar becomes an off-canvas drawer (`position: fixed`, `width:
  min(80vw, 260px)`), translated off-screen by default.
- A fixed hamburger button (`#sidebar-toggle`, top-left) slides it in and out.
  It carries `aria-controls="sidebar"`, `aria-expanded`, and an `aria-label`
  that flips between "Show sessions" / "Hide sessions".
- While open, a semi-transparent backdrop (`#sidebar-backdrop`) covers the rest
  of the screen; clicking it closes the drawer, as does `Escape`.
- The drawer auto-closes after selecting a session or starting a new chat, so
  the user lands straight in the conversation.

Above 700px nothing changes: the sidebar stays pinned in the grid and the
toggle button is hidden.

## Verification

`uv run python scripts/debug_mobile_sidebar.py` drives the flow headlessly at
390px and 1200px against the `tests_e2e` stub backend, asserting the drawer
position at each step and writing screenshots to
`screenshots/mobile_sidebar/`.
