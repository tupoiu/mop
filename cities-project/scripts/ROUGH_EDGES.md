# Rough edges — published viewer

A Claude-generated list of known rough edges in the static viewer published by
`publish_viewer.py`. Nothing here is a blocker; it is what I'd expect to trip over.
Ordered roughly by how likely it is to bite.

## Correctness

**`recall` events are ignored when computing lifespans.** `lifespans()` in
`viewer_static/index.html` only handles `commit` and `evict`, but Memphis recalls a work
from the archive every 10 commits (`recall_every`), and the ledger records `recall`
events. A recalled work keeps the `died` mark from its eviction, and a re-evicted one
just overwrites it. Concretely, memphis `w0001` (commit → evict → recall → evict →
recall) currently renders the **remembered** badge, the text "forgotten 2026-08-02…",
and "lived 34 works" all at once — the badge is right, the other two are not. The fix
is to track lifespans as a list of intervals rather than one `born`/`died` pair.

**`evicted` is the last eviction, not the current state.** `city_payload` takes the
newest `evict` entry, so any recalled work shows a "forgotten" date while sitting in the
zeitgeist. Same root cause as above, in the Python rather than the JS.

**A failed fetch renders a blank page.** `loadCity` has no error handling, so a missing
or malformed city JSON leaves the main area empty with only a console error. Silent
failure is the worst outcome for a page nobody is monitoring.

## Published-copy staleness

**The data is a snapshot with no date on it.** Nothing on the page says when it was
generated, so a copy that is six months behind the source looks exactly like a fresh
one. A "generated <date>" line in the footer would cost nothing.

**Nothing enforces republishing.** If a city advances and `publish_viewer.py` isn't
re-run, the site quietly serves old works. A CI step, or a git hook, would close this.

**`publish_viewer.py` wipes the output directory.** That is deliberate — it is how a
deleted city stops being served — but anything else placed in `projects/cities/` by hand
is destroyed on the next run. Don't keep anything there that the script doesn't write.

## Scale

**Each city loads as a single JSON payload.** Kidlington is already ~116 KB for 50
works, because every work's full text plus the whole ledger arrives in one fetch. This
grows linearly with no pagination and no lazy loading; at a few hundred works it's a
noticeable wait on mobile.

**`render()` rebuilds every work on every keystroke.** Typing in the search box
re-generates the entire `innerHTML` for all 50 articles per character. Fine at this
size, visibly janky at ten times it.

**The strip doesn't scale.** Each work is a fixed 10px cell in a horizontally
scrolling row, so a long-running city becomes a very long scrub bar with no zoom or
overview level.

## Interaction

**The search cursor always jumps to the end.** Because `render()` replaces the input
element, the handler re-focuses it and calls `setSelectionRange(len, len)`. Editing in
the middle of a query is impossible — the caret snaps to the end after each character.

**No state in the URL.** The selected city, filter, search and scroll position live only
in memory, so you can't link anyone to a specific city or work, and a refresh always
drops you back on the first city alphabetically.

**The strip isn't keyboard accessible.** The cells are `<i>` elements with a click
handler and a `title` tooltip — not focusable, not tabbable, no accessible name. Same for
the tooltip-only lifespan information.

**No dark-mode toggle.** The page follows `prefers-color-scheme` only, with no override.

## Presentation

**Work text renders as plain text.** `white-space: pre-wrap` preserves the line breaks
poetry needs, but Memphis writes markdown, so its works display raw `**asterisks**` and
backticks. Making this per-city is a charter-level decision, not just a viewer one.

**The overview's markdown renderer is a stub.** `md()` handles headings, bullets, bold
and inline code, and silently drops everything else — links, tables, block quotes, nested
lists, fenced code. `OVERVIEW.md` is effectively constrained to that subset until it's
replaced (there's a matching TODO at the function).

**`OVERVIEW.md` points at things that aren't published.** It refers the reader to
`versions/protocols/`, which lives in the source repo and is deliberately not copied, so
the reference is a dead end for a visitor.

**No page metadata.** No description, no Open Graph tags, no favicon; the title is
"Cities — viewer", which reads as a dev tool rather than a public page.

## Hosting

**No `.nojekyll`.** GitHub Pages runs the site through Jekyll, which skips files and
directories whose names begin with an underscore. Nothing published today starts with
one, so this is latent — but a city named `_foo` would silently never appear.

**The homepage link isn't reproducible.** The `Cities` entry in the site's root
`index.html` was added by hand. `publish_viewer.py` doesn't touch it, so it survives a
republish, but a fresh clone of the site repo won't have it unless it's committed.
