# TODO — Code Visualisations work type

Implementing the "Visualisations of code" item from [roadmap.md](roadmap.md): a work
becomes a Python script that generates a 256×256 numpy array of floats, rendered as a
greyscale PNG.

Scope is a **proof of concept**. Tick items as they land.

## Decisions taken

- **A work is still just the text file.** The script *is* the work. Validation and
  rendering are **post-processing** on a committed work, not a second artifact type in
  the core model. This is what keeps the change small.
- **No agent tool / MCP.** Rejected for the PoC. It would make the Author multi-turn and
  agentic, and its stdout would no longer be guaranteed to be the work itself. The Author
  stays a pure text function (`--tools ""`, stdout in, work out).
- **The validator is a generic city-config feature**, not a code-viz special case. A city
  declares an optional validator command; the code-viz validator will be one instance of
  it. The word budget for sentences is now enforced this way too.
- **A rejected work stays in the log but never enters the zeitgeist.** The log is
  permanent and takes everything; the zeitgeist is the Author's memory and takes only
  what passed. So a rejected work is kept and readable forever, but no Author ever reads
  it and it shapes nothing that follows. It still spends its work id.
- **Staying on the `claude` CLI.** No harness change.
- **One composite validator script for code-viz.** `validator_cmd` stays a single
  command rather than growing into a list. Every code-viz check — the line cap, the
  array's shape and dtype, rendering — lives in one script, which also means a work is
  executed once rather than once per check. Revisit only if a second work type needs to
  mix and match checks.

## Done

- [x] **Remove truncation from `commit_work()`.** It word-truncated against `max_words`,
      which would have destroyed a multi-line script. Works are now stored verbatim;
      `truncated` is gone from new ledger entries (`words` is still recorded, and
      `viewer.py` already tolerates the missing key). Replaced
      `test_word_cap_truncates` with `test_work_is_stored_verbatim` +
      `test_multiline_work_survives_commit`.

## 1. Generic validator in the city config — done

- [x] Optional `validator_cmd: list[str]` in `CityConfig` and `city.json`, following the
      existing `author_cmd` / `archivist_cmd` convention. Absent or empty means no
      validation, so **every existing city under `cities/` keeps working untouched** —
      they have no `validator_cmd` and now accept every work unjudged.
- [x] Run it after commit: the work's path is appended to the command, exit `0` means
      valid, non-zero means rejected with stderr as the reason. Language-agnostic. Runs
      in a neutral temp cwd, as the agents do, so a validator that executes the work it
      judges cannot see the City it is judging it for.
- [x] A missing or unrunnable validator **rejects** rather than silently permitting.
- [x] New `reject` ledger event (`work_id`, `reason`, `rejected`) alongside `commit` /
      `evict` / `recall`, so a run's validity history is inspectable after the fact.
- [x] Failure policy settled: log yes, zeitgeist never (see Decisions above).
- [x] `--validator-cmd` and `--no-validate` options on `city.py init`.
- [x] **`max_words` moved out of the core loop into a validator.** New
      `validators/max_words.py` — a standalone, dependency-free tool. `city.py init`
      wires it up by default via `sentence_validator_cmd(max_words)`, using absolute
      paths and `sys.executable` because validators run from a neutral cwd. `max_words`
      is gone from `CityConfig`; `--max-words` now only feeds that default validator.
- [x] Tests: validator absent, rejects, reason recorded, id still spent, rejected work
      absent from the prompt, unrunnable validator, and the real sentence validator
      enforcing its budget. **26 tests pass.**
- [ ] Test the `VALIDATOR_TIMEOUT` path — the only branch of `validate_work()` not yet
      covered.

## 2. The code-viz validator itself

One script, `validators/code_viz.py`, following the same contract as
`validators/max_words.py`: work path as the last argument, exit 0 to accept, reason on
stderr to reject. It performs each check in order and stops at the first failure.

- [ ] Add `numpy` to `pyproject.toml` (currently only `typer`), plus a PNG encoder —
      numpy doesn't make PNGs directly, so use Pillow (or something else if that doesn't
      work). Note this breaks `max_words.py`'s dependency-free property for validators as
      a class, though that script itself stays dependency-free.
- [ ] Line cap first, before executing anything — it's the cheapest check and needs no
      subprocess. Roadmap asks for under 100 lines; make it a `--max-lines` flag.
- [ ] Execute the work and obtain its array. **Decide the hand-off**: does the script
      print the array, expose a known function, or write a `.npy`? The roadmap prompt
      only says "generates a 256×256 numpy array", so this contract needs pinning down
      and stating in the charter.
- [ ] Assert 256×256, float dtype, all finite.
- [ ] Render array → fixed-size greyscale PNG, written as `w####.png` beside the work.
      **Decide** whether rendering belongs in the validator at all: it is a side effect,
      not a judgement, but keeping it here means the work is executed exactly once.
- [ ] **Sandbox and timeout.** This executes model-generated code. `city.py` already
      gives validators a neutral cwd and a 120s timeout, which is a starting point and
      not sufficient on its own.
- [ ] Tests with fixture scripts: valid, too many lines, wrong shape, wrong dtype,
      contains NaN/inf, raises on import, never terminates.

## 3. The code-viz work variant

- [ ] Write `versions/work-variants/code-viz.md` alongside `sentence.md`.
- [ ] Add a code-viz charter — `DEFAULT_CHARTER` is sentence-specific. The roadmap's
      prompt text is the starting point, minus its `validate_output.py` line, since the
      Author has no tools and cannot self-validate.
- [ ] **Work file extension.** `log_works()`, `zeitgeist_works()`, `recall()`,
      `evict_overflow()` and the archive index all glob `w*.md` — 13 such assumptions in
      `city.py`. A `.py` work needs the suffix to become **plain config** (e.g.
      `work_suffix`). **Highest-risk item here** — those globs are load-bearing across the
      write path, eviction and recall.
- [ ] **Archive index summary.** `archive_index()` uses a work's first 14 words as its
      summary, which is meaningless for a script. Needs to key off config, not a variant.
- [ ] Note `viewer.py:65` also globs `w*.md`, to decide the archive state of a work.
      Viewer work is out of scope, but once the suffix changes this **silently misreports**
      a code-viz city's archive rather than failing — so it needs at least a glance.
- [ ] End-to-end test of a code-viz city with a faked author, as `test_city.py` already
      does for sentences.

**No `work_variant` config key.** Cut by decision. A city is already fully described by
its `charter`, its `validator_cmd` and its work suffix; a variant label in `city.json`
would be redundant, and nothing would read it. "Variant" stays what it already is in this
repo — a document under `versions/work-variants/`, not configuration.

## Explicitly out of scope for now

- **Viewer changes.** `viewer.py` and `viewer_static/index.html` will not show the PNGs
  yet; they render a `text` field only. Deferred by decision, not forgotten.
- **MCP / author-callable validation tool.** Confirmed feasible on the `claude` CLI via
  `--mcp-config` + `--strict-mcp-config` + `--tools`, if in-work iteration ever becomes
  the point. Would additionally require fenced-code-block extraction from stdout.
- Other roadmap work types: website, ASCII art, jj diff viewer.
- Better archivist, multiple authors, randomness seeding.

## Open questions

- **Does a rejected work cost the run anything?** Right now a rejection simply spends an
  id, so a city whose Author reliably fails could reach `total_works` with an almost
  empty zeitgeist. Acceptable for a PoC; may want a retry or a cap later.
- **Does the Author see prior scripts, or the images they produced?** Text is the easy
  path and the assumed one; showing images would need a multimodal author command.
