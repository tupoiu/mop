### Basic log

All works live in one append-only `log/` folder which the Author cannot see and which
is **never evicted from** — it is the complete, permanent record of the City, and what
the human reads at the end.

The zeitgeist and the archive are sets of links into `log/`:

- `zeitgeist/` — the Author's working memory: **hard links** to log entries. Eviction
  removes a hard link from here; the log copy persists untouched.
- `archive/` — the Archivist's domain: links (symlinks are fine here) to works evicted
  from the zeitgeist. The Archivist indexes and serves works from the archive.

No file ever moves or disappears: works only change which set of links points at them.
Hard links (rather than symlinks) in the zeitgeist mean the entries *are* the content —
they resolve without `log/` being visible at all.

#### Layout

```
city/
  log/            # every work ever, append-only, permanent; invisible to the Author
  zeitgeist/      # hard links to log entries — the Author's working memory
  archive/        # links to evicted works, owned by the Archivist
  workbench/      # where the Author writes; wiped after each work is committed
```

#### Sandboxing with bwrap

The Author runs inside a bubblewrap mount namespace where only its two directories are
bound — `log/` and `archive/` are simply never mounted, so they don't exist in the
Author's world:

```bash
bwrap \
  --ro-bind /usr /usr ... \
  --bind "$CITY/workbench" /city/workbench \
  --ro-bind "$CITY/zeitgeist" /city/zeitgeist \
  --unshare-all \
  author-command
```

No root, no separate unix users, and stronger than permission bits. The scripts run
outside the sandbox with full access.

#### Write path

The Author never writes into `log/`, `zeitgeist/`, or `archive/`:

1. The Author writes their work into `workbench/`.
2. When the Author finishes, `commit-work` runs programmatically (outside the sandbox):
   it copies the work into `log/` (stamping id + created date), hard-links it into
   `zeitgeist/`, and cleans up `workbench/`.
3. The taste metric / Memory Daemon then decides whether anything should be evicted
   (hard link removed from `zeitgeist/`, link added to `archive/`).

#### As scripts

The whole protocol is a small set of scripts, roughly:

- `run-author` — invoke the Author inside the bwrap sandbox.
- `commit-work` — copy workbench → log, stamp metadata, hard-link into zeitgeist, wipe
  workbench.
- `evict <work-id>` — remove the work's zeitgeist hard link, add an archive link
  (Memory Daemon / taste metric).
- `recall <work-id>` — remove the archive link, re-hard-link into zeitgeist
  (Archivist only).

Metadata (ids, dates, citation counts, the eviction ledger) lives outside the sandbox
too — e.g. a `city.jsonl` maintained only by the scripts — so the zeitgeist stays
uncontaminated.
