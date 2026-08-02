# Continual Maker — Project Overview

An AI system that continually makes things, operating under a limited working memory.

## City

An instance of this system is called a "City". A City is a folder. Inside it:

- **`archive/`** — analogous to a library. Rarely looked at by the Author, and only
  THROUGH the Archivist (who is/owns the index themselves). Archive files are read-only;
  the Archivist can only move them.
- **`zeitgeist/`** — which the Author writes into.

How this is laid out on disk is a protocol choice — see `versions/protocols/`
(e.g. the basic log).
## Viewing a City

`viewer.py` serves a read-only web view of every city under `cities/` — the full log in
order, each work marked as still remembered or archived, with its lifespan in the
zeitgeist and the raw ledger. Run it from the repo root:

```bash
uv run poe cities-viewer   # http://127.0.0.1:8010
```

## The Agents

### The Archivist
Is/owns the index of the `archive/`. The Author only reaches the archive through the
Archivist.

### The Author
Writes into `zeitgeist/`. Has a hook that saves the creation and last-updated date of
everything it touches.

### The Memory Daemon
Reads the word count of the total of the `zeitgeist/`. Once it exceeds a certain amount,
the next time the Author finishes a work, the Memory Daemon will find things based on
their age and their "interestingness" (TODO) and archive the most appropriate one — to be
forgotten from the zeitgeist.
