// Message text search for the palette's "//" mode. No DOM.
// See specs/command-palette/spec.md.

import { LOGGED_OUT, loggedOut, request } from "./api.js";

export const TEXT_PREFIX = "//";
export const MIN_QUERY = 2;
const DEBOUNCE_MS = 150;
const LIMIT = 50;

// The query after "//", or null when the input is not in text mode.
export function textQuery(value) {
  const raw = value.trimStart();
  return raw.startsWith(TEXT_PREFIX) ? raw.slice(TEXT_PREFIX.length).trim() : null;
}

// The server counts code points. JS strings index UTF-16 units.
function utf16Offset(text, codePoints) {
  let units = 0;
  let seen = 0;
  for (const ch of text) {
    if (seen === codePoints) break;
    units += ch.length;
    seen += 1;
  }
  return units;
}

// A renderLabel() match for the hit's snippet, or null for an empty range.
export function snippetMatch(hit) {
  const start = utf16Offset(hit.snippet, hit.match_start);
  const end = utf16Offset(hit.snippet, hit.match_end);
  return end > start ? { kind: "exact", ranges: [[start, end]] } : null;
}

async function fetchHits(query, signal) {
  const params = new URLSearchParams({ q: query, limit: String(LIMIT) });
  const resp = await request(`/api/search?${params}`, { signal });
  if (loggedOut(resp)) throw new Error(LOGGED_OUT);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return (await resp.json()).results;
}

// Debounced search. `view` is { query, status, hits }.
// status: idle | short | loading | done | error.
// `onResult` runs when a response lands. Older responses are dropped.
export function createTextSearch(onResult, { search = fetchHits, delayMs = DEBOUNCE_MS } = {}) {
  let view = { query: "", status: "idle", hits: [] };
  let timer = null;
  let controller = null;
  // Bumped on every new query, so a late response can tell it is stale.
  let seq = 0;

  function cancel() {
    seq += 1;
    clearTimeout(timer);
    timer = null;
    if (controller) controller.abort();
    controller = null;
  }

  function reset() {
    cancel();
    view = { query: "", status: "idle", hits: [] };
  }

  async function run(query, id) {
    controller = new AbortController();
    try {
      const hits = await search(query, controller.signal);
      if (id === seq) view = { query, status: "done", hits };
    } catch {
      if (id === seq) view = { query, status: "error", hits: [] };
    }
    if (id === seq) onResult(view);
  }

  // Old hits stay on screen while the new query loads. This avoids flicker.
  function request(query) {
    if (query === view.query && view.status !== "idle") return;
    cancel();
    if (query.length < MIN_QUERY) {
      view = { query, status: "short", hits: [] };
      return;
    }
    view = { query, status: "loading", hits: view.hits };
    const id = seq;
    timer = setTimeout(() => run(query, id), delayMs);
  }

  return {
    request,
    reset,
    get view() {
      return view;
    },
  };
}
