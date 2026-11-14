// Chat title matching for the palette's "/" mode. Pure functions, no DOM.
// See specs/command-palette/spec.md.

function editDistance(a, b) {
  let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
  for (let i = 1; i <= a.length; i++) {
    const cur = [i];
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
    }
    prev = cur;
  }
  return prev[b.length];
}

// Typo budget. Short queries get none, or "ai" would match almost anything.
function typoBudget(query) {
  if (query.length >= 8) return 2;
  if (query.length >= 4) return 1;
  return 0;
}

// Each word starts at or after `from`, at the start of a title word.
function wordStartIndex(title, word, from) {
  for (let at = title.indexOf(word, from); at >= 0; at = title.indexOf(word, at + 1)) {
    if (at === 0 || !/[\p{L}\p{N}]/u.test(title[at - 1])) return at;
  }
  return -1;
}

// Every query word starts a title word, in order, with gaps allowed.
function wordsInOrder(title, query) {
  const words = query.split(/\s+/).filter(Boolean);
  if (words.length < 2) return null;
  const ranges = [];
  let from = 0;
  for (const w of words) {
    const at = wordStartIndex(title, w, from);
    if (at < 0) return null;
    ranges.push([at, at + w.length]);
    from = at + w.length;
  }
  return ranges;
}

// The title window closest to the query, if within the typo budget.
function fuzzyWindow(title, query) {
  const k = typoBudget(query);
  if (!k) return null;
  let best = null;
  for (let start = 0; start < title.length; start++) {
    for (let len = query.length - k; len <= query.length + k; len++) {
      if (len < 1 || start + len > title.length) continue;
      const d = editDistance(title.slice(start, start + len), query);
      if (d <= k && (!best || d < best.d)) best = { d, range: [start, start + len] };
    }
  }
  return best && [best.range];
}

// Exact: the title contains the query. Close: words in order, or a near-typo.
export function matchTitle(title, query) {
  const t = title.toLowerCase();
  const at = t.indexOf(query);
  if (at >= 0) return { kind: "exact", ranges: [[at, at + query.length]] };
  const ranges = wordsInOrder(t, query) || fuzzyWindow(t, query);
  return ranges && { kind: "close", ranges };
}

function byNewest(a, b) {
  return (b.session.updated_at || "").localeCompare(a.session.updated_at || "");
}

const DAY_MS = 24 * 60 * 60 * 1000;

// Local time: "09:17" today, then "yesterday", "N days ago", then a date.
export function recency(iso, now = new Date()) {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "";
  const startOfDay = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((startOfDay(now) - startOfDay(then)) / DAY_MS);
  if (days <= 0) {
    return then.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
  }
  if (days === 1) return "yesterday";
  if (days < 30) return `${days} days ago`;
  const date = { day: "numeric", month: "short" };
  if (then.getFullYear() !== now.getFullYear()) date.year = "numeric";
  return then.toLocaleDateString("en-GB", date);
}

// Bare query lists every chat. Otherwise exact matches first, then close ones.
// Returns [{ session, match }], where match is null for the bare list.
export function searchChats(sessions, query) {
  if (!query) {
    return sessions.map((session) => ({ session, match: null })).sort(byNewest);
  }
  const hits = [];
  for (const session of sessions) {
    if (!session.title) continue;
    const match = matchTitle(session.title, query);
    if (match) hits.push({ session, match });
  }
  const exact = hits.filter((h) => h.match.kind === "exact").sort(byNewest);
  const close = hits.filter((h) => h.match.kind === "close").sort(byNewest);
  return [...exact, ...close];
}
