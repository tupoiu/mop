let activeSessionId = null;
// Last /api/sessions result. The palette's chat search reads it.
let sessionsCache = [];

// Web tools for the next turn. In memory only: resets on reload.
const DEFAULT_WEB = { search: true, fetch: false };
const webAccess = { ...DEFAULT_WEB };

// --- API helpers ---

async function api(method, path, body) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const resp = await fetch(path, {
    method,
    headers,
    credentials: "include",
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return resp.json();
}

// --- Session list ---

async function loadSessions() {
  const { sessions } = await api("GET", "/api/sessions");
  sessionsCache = sessions;
  const list = document.getElementById("session-list");
  list.innerHTML = "";
  for (const s of sessions) {
    const li = document.createElement("li");
    li.textContent = s.title || s.id.slice(0, 8);
    li.dataset.sessionId = s.id;
    if (s.id === activeSessionId) li.classList.add("active");
    li.addEventListener("click", () => selectSession(s.id));
    list.appendChild(li);
  }
}

async function selectSession(sessionId) {
  activeSessionId = sessionId;
  closeSidebar();
  document.querySelectorAll("#session-list li").forEach((li) => {
    li.classList.toggle("active", li.dataset.sessionId === sessionId);
  });
  resetAllyPanel();
  const { messages } = await api("GET", `/api/sessions/${sessionId}/messages`);
  renderHistory(messages);
}

// --- Sidebar drawer (mobile) ---

function setSidebarOpen(open) {
  const sidebar = document.getElementById("sidebar");
  const toggle = document.getElementById("sidebar-toggle");
  const backdrop = document.getElementById("sidebar-backdrop");
  sidebar.classList.toggle("open", open);
  backdrop.hidden = !open;
  toggle.setAttribute("aria-expanded", String(open));
  toggle.setAttribute("aria-label", open ? "Hide sessions" : "Show sessions");
}

function closeSidebar() {
  setSidebarOpen(false);
}

function watchSidebarToggle() {
  const toggle = document.getElementById("sidebar-toggle");
  const backdrop = document.getElementById("sidebar-backdrop");
  toggle.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") === "true";
    setSidebarOpen(!open);
  });
  backdrop.addEventListener("click", closeSidebar);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeSidebar();
  });
}

// --- Conversation rendering ---

// Auto-scroll only while the user is parked at the bottom; if they have
// scrolled up to read, new content must not yank them back down.
let stickToBottom = true;
const STICK_THRESHOLD_PX = 8;

function isAtBottom(conv) {
  return conv.scrollHeight - conv.scrollTop - conv.clientHeight <= STICK_THRESHOLD_PX;
}

function watchConversationScroll() {
  const conv = document.getElementById("conversation");
  if (!conv) return;
  conv.addEventListener("scroll", () => {
    stickToBottom = isAtBottom(conv);
  });
}

function scrollToBottom({ force = false } = {}) {
  const conv = document.getElementById("conversation");
  if (!force && !stickToBottom) return;
  conv.scrollTop = conv.scrollHeight;
  stickToBottom = true;
}

function appendUserBubble(text) {
  const conv = document.getElementById("conversation");
  const div = document.createElement("div");
  div.className = "bubble user";
  div.textContent = text;
  conv.appendChild(div);
  scrollToBottom({ force: true });
}

function makeAssistantBubble() {
  const conv = document.getElementById("conversation");
  const div = document.createElement("div");
  div.className = "bubble assistant";
  conv.appendChild(div);
  return div;
}

function appendToolBlock(summaryText, bodyText) {
  const conv = document.getElementById("conversation");
  const details = document.createElement("details");
  details.className = "tool-block";
  const summary = document.createElement("summary");
  summary.textContent = summaryText;
  details.appendChild(summary);
  const pre = document.createElement("pre");
  pre.textContent = bodyText;
  details.appendChild(pre);
  conv.appendChild(details);
  scrollToBottom();
}

function renderHistory(messages) {
  const conv = document.getElementById("conversation");
  conv.innerHTML = "";
  for (const msg of messages) {
    const content = JSON.parse(msg.content_json);
    if (msg.role === "user") {
      appendUserBubble(content.text || "");
    } else if (msg.kind === "text") {
      const div = document.createElement("div");
      div.className = "bubble assistant";
      div.textContent = content.text || "";
      conv.appendChild(div);
    } else if (msg.kind === "tool_call") {
      appendToolBlock(`Tool: ${content.name}`, JSON.stringify(content.input, null, 2));
    } else if (msg.kind === "tool_result") {
      appendToolBlock(
        `Result${content.is_error ? " (error)" : ""}`,
        content.output,
      );
    }
  }
  scrollToBottom({ force: true });
}

// --- Model statusline ---

let modelText = "";

function webLabel() {
  const on = [];
  if (webAccess.search) on.push("search");
  if (webAccess.fetch) on.push("fetch");
  return on.length ? `web: ${on.join("+")}` : "offline";
}

function renderModelLine() {
  const line = document.getElementById("model-line");
  if (!line) return;
  line.textContent = [modelText, webLabel()].filter(Boolean).join(" \u00b7 ");
}

async function loadModelLine() {
  renderModelLine();
  let info;
  try {
    info = await api("GET", "/api/model");
  } catch {
    return; // Statusline is informational; a failure leaves the model part blank.
  }
  modelText = `${info.backend} \u00b7 ${info.model}`;
  renderModelLine();
  const ally = document.getElementById("ally-model");
  if (ally) ally.textContent = info.ally_model;
}

// --- Ally summary panel (ephemeral; never persisted) ---

function allyLengthString(data) {
  const agent = data.agent_words ?? "";
  const user = data.user_words ?? "";
  const messages = data.message_count ?? "";
  return `${agent}/${user}W (A/U), ${messages}M`;
}

function resetAllyPanel() {
  const topic = document.getElementById("ally-topic");
  const cls = document.getElementById("ally-class");
  const time = document.getElementById("ally-time");
  const length = document.getElementById("ally-length");
  if (topic) topic.textContent = "";
  if (cls) cls.textContent = "";
  if (time) time.textContent = "";
  if (length) length.textContent = "";
  const panel = document.getElementById("ally-panel");
  if (panel) panel.classList.remove("warning");
  const warning = document.getElementById("ally-warning");
  if (warning) warning.hidden = true;
}

// --- SSE consumer (fetch + ReadableStream; native EventSource can't POST a body) ---

function parseSSEBlock(block) {
  let type = null;
  let dataStr = null;
  for (const line of block.split("\n")) {
    if (line.startsWith("event: ")) type = line.slice(7);
    else if (line.startsWith("data: ")) dataStr = line.slice(6);
  }
  if (!type || !dataStr) return null;
  try {
    return { type, data: JSON.parse(dataStr) };
  } catch {
    return null;
  }
}

async function streamTurn(sessionId, userContent) {
  const resp = await fetch(`/api/sessions/${sessionId}/messages`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      content: userContent,
      web_search: webAccess.search,
      web_fetch: webAccess.fetch,
    }),
  });

  const assistantBubble = makeAssistantBubble();

  if (!resp.ok) {
    assistantBubble.textContent = `Error: HTTP ${resp.status}`;
    return;
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    outer: while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop(); // retain incomplete trailing chunk
      for (const block of parts) {
        if (!block.trim()) continue;
        const event = parseSSEBlock(block);
        if (!event) continue;
        const { type, data } = event;
        if (type === "text") {
          assistantBubble.textContent += data.text;
          scrollToBottom();
        } else if (type === "tool_call") {
          appendToolBlock(`Tool: ${data.name}`, JSON.stringify(data.input, null, 2));
        } else if (type === "tool_result") {
          appendToolBlock(
            `Result${data.is_error ? " (error)" : ""}`,
            data.output,
          );
        } else if (type === "ally_metrics") {
          const length = document.getElementById("ally-length");
          if (length) length.textContent = allyLengthString(data);
          const time = document.getElementById("ally-time");
          if (time) time.textContent = data.uk_time ?? "";
        } else if (type === "ally_summary") {
          const topic = document.getElementById("ally-topic");
          if (topic) topic.textContent = data.topic ?? "";
          const cls = document.getElementById("ally-class");
          if (cls) cls.textContent = data.classification ?? "";
          const time = document.getElementById("ally-time");
          if (time) time.textContent = data.uk_time ?? "";
          const length = document.getElementById("ally-length");
          if (length) length.textContent = allyLengthString(data);
          const panel = document.getElementById("ally-panel");
          const warning = document.getElementById("ally-warning");
          if (data.warning) {
            if (panel) panel.classList.add("warning");
            if (warning) warning.hidden = false;
          } else {
            if (panel) panel.classList.remove("warning");
            if (warning) warning.hidden = true;
          }
        } else if (type === "done") {
          if (!assistantBubble.textContent) assistantBubble.remove();
          await loadSessions();
          break outer;
        } else if (type === "error") {
          assistantBubble.textContent = `Error: ${data.message}`;
          break outer;
        }
      }
    }
  } finally {
    reader.releaseLock();
  }
}

// --- Commands ---

async function newChat() {
  document.getElementById("composer-input").focus();
  const session = await api("POST", "/api/sessions", {});
  activeSessionId = session.id;
  await loadSessions();
  document.getElementById("conversation").innerHTML = "";
  resetAllyPanel();
  closeSidebar();
}

// Shows the current state and what running the toggle changes it to.
function onOff(flag) {
  return flag ? "on -> off" : "off -> on";
}

function setWeb(search, fetch) {
  webAccess.search = search;
  webAccess.fetch = fetch;
  renderModelLine();
}

// Labels are functions so toggles show the current state.
const COMMANDS = [
  {
    label: () => "/ Search chats\u2026",
    keepOpen: true,
    run: () => {
      document.getElementById("palette-input").value = "/";
      paletteIndex = 0;
      renderPalette();
    },
  },
  { label: () => "New Chat", run: newChat },
  {
    label: () => `Toggle Web Search (${onOff(webAccess.search)})`,
    run: () => setWeb(!webAccess.search, webAccess.fetch),
  },
  {
    label: () => `Toggle Web Fetch (${onOff(webAccess.fetch)})`,
    run: () => setWeb(webAccess.search, !webAccess.fetch),
  },
  {
    label: () => {
      const offline = !webAccess.search && !webAccess.fetch;
      return `Toggle Offline (${onOff(offline)})`;
    },
    run: () => {
      if (webAccess.search || webAccess.fetch) setWeb(false, false);
      else setWeb(DEFAULT_WEB.search, DEFAULT_WEB.fetch);
    },
  },
];

// --- Chat search (palette "/" mode) ---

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
function matchTitle(title, query) {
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
function recency(iso, now = new Date()) {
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

function chatItem(session, match) {
  return {
    label: () => session.title || session.id.slice(0, 8),
    match,
    meta: recency(session.updated_at),
    // Focus the composer, so the user can type in the chat they picked.
    run: () => {
      document.getElementById("composer-input").focus();
      return selectSession(session.id);
    },
  };
}

// Bare "/" lists every chat. Otherwise exact matches first, then close ones.
function searchChats(query) {
  if (!query) {
    return sessionsCache
      .map((session) => ({ session }))
      .sort(byNewest)
      .map(({ session }) => chatItem(session, null));
  }
  const hits = [];
  for (const session of sessionsCache) {
    if (!session.title) continue;
    const match = matchTitle(session.title, query);
    if (match) hits.push({ session, match });
  }
  const exact = hits.filter((h) => h.match.kind === "exact").sort(byNewest);
  const close = hits.filter((h) => h.match.kind === "close").sort(byNewest);
  return [...exact, ...close].map(({ session, match }) => chatItem(session, match));
}

// Colour only the matched parts, so the title stays readable.
function renderLabel(li, text, match) {
  if (!match) {
    li.append(text);
    return;
  }
  let pos = 0;
  for (const [start, end] of match.ranges) {
    li.append(text.slice(pos, start));
    const mark = document.createElement("span");
    mark.className = `match-${match.kind}`;
    mark.textContent = text.slice(start, end);
    li.append(mark);
    pos = end;
  }
  li.append(text.slice(pos));
}

// --- Command palette ---

let paletteMatches = [];
let paletteIndex = 0;
let paletteReturnFocus = null;

function isPaletteOpen() {
  return !document.getElementById("palette").hidden;
}

function renderPalette() {
  const raw = document.getElementById("palette-input").value.trimStart().toLowerCase();
  const chatMode = raw.startsWith("/");
  const query = chatMode ? raw.slice(1).trim() : raw.trim();
  paletteMatches = chatMode
    ? searchChats(query)
    : COMMANDS.filter((c) => c.label().toLowerCase().includes(query));
  paletteIndex = Math.min(paletteIndex, Math.max(paletteMatches.length - 1, 0));
  const list = document.getElementById("palette-list");
  list.innerHTML = "";
  if (!paletteMatches.length) {
    const li = document.createElement("li");
    li.className = "palette-empty";
    li.textContent = chatMode ? "No matching chats" : "No matching commands";
    list.appendChild(li);
    return;
  }
  paletteMatches.forEach((cmd, i) => {
    const li = document.createElement("li");
    li.id = `palette-item-${i}`;
    li.setAttribute("role", "option");
    li.setAttribute("aria-selected", String(i === paletteIndex));
    const label = document.createElement("span");
    label.className = "palette-label";
    renderLabel(label, cmd.label(), cmd.match);
    li.append(label);
    if (cmd.meta) {
      const meta = document.createElement("span");
      meta.className = "palette-meta";
      meta.textContent = cmd.meta;
      li.append(meta);
    }
    li.addEventListener("mousemove", () => {
      if (paletteIndex === i) return;
      paletteIndex = i;
      renderPalette();
    });
    li.addEventListener("click", () => runPaletteCommand(i));
    list.appendChild(li);
  });
  const input = document.getElementById("palette-input");
  input.setAttribute("aria-activedescendant", `palette-item-${paletteIndex}`);
  document.getElementById(`palette-item-${paletteIndex}`).scrollIntoView({ block: "nearest" });
}

function openPalette() {
  paletteReturnFocus = document.activeElement;
  const input = document.getElementById("palette-input");
  input.value = "";
  paletteIndex = 0;
  document.getElementById("palette").hidden = false;
  renderPalette();
  input.focus();
}

function closePalette() {
  document.getElementById("palette").hidden = true;
  if (paletteReturnFocus && paletteReturnFocus.focus) paletteReturnFocus.focus();
  paletteReturnFocus = null;
}

async function runPaletteCommand(i) {
  const cmd = paletteMatches[i];
  if (!cmd) return;
  if (!cmd.keepOpen) closePalette();
  await cmd.run();
}

function watchPalette() {
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.code === "KeyP") {
      e.preventDefault();
      if (isPaletteOpen()) closePalette();
      else openPalette();
    }
  });
  const input = document.getElementById("palette-input");
  input.addEventListener("input", () => {
    paletteIndex = 0;
    renderPalette();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!paletteMatches.length) return;
      const step = e.key === "ArrowDown" ? 1 : -1;
      paletteIndex = (paletteIndex + step + paletteMatches.length) % paletteMatches.length;
      renderPalette();
    } else if (e.key === "Enter") {
      e.preventDefault();
      runPaletteCommand(paletteIndex);
    } else if (e.key === "Escape") {
      e.preventDefault();
      closePalette();
    }
  });
  document.getElementById("palette-backdrop").addEventListener("click", closePalette);
}

// --- Init ---

async function init() {
  watchConversationScroll();
  watchSidebarToggle();
  watchPalette();
  await loadSessions();
  await loadModelLine();

  document.getElementById("new-chat").addEventListener("click", newChat);

  document.getElementById("composer-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      document.getElementById("composer").requestSubmit();
    }
  });

  document.getElementById("composer").addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = document.getElementById("composer-input");
    const content = input.value.trim();
    if (!content) return;
    if (!activeSessionId) {
      const session = await api("POST", "/api/sessions", {});
      activeSessionId = session.id;
      await loadSessions();
    }
    input.value = "";
    appendUserBubble(content);
    await streamTurn(activeSessionId, content);
  });
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", init);
}
