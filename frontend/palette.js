// Command palette: Ctrl+Shift+P. See specs/command-palette/spec.md.

import { renderModelLine } from "./ally.js";
import { api } from "./api.js";
import { recency, searchChats } from "./chat-search.js";
import {
  deleteSession,
  newChat,
  renameSession,
  setSessionModel,
  selectSession,
  sessionLabel,
  stepSession,
} from "./sessions.js";
import { DEFAULT_WEB, state } from "./state.js";
import { createTextSearch, MIN_QUERY, snippetMatch, textQuery } from "./text-search.js";
import { addNotice } from "./transcript.js";
import { addRandomWords } from "./words.js";

function composerInput() {
  return document.getElementById("composer-input");
}

// Shows the current state and what running the toggle changes it to.
function onOff(flag) {
  return flag ? "on -> off" : "off -> on";
}

function setWeb(search, fetch) {
  state.web.search = search;
  state.web.fetch = fetch;
  renderModelLine();
}

// Labels are functions so toggles show the current state.
const COMMANDS = [
  {
    label: () => "/ Search chats…",
    keepOpen: true,
    run: () => {
      document.getElementById("palette-input").value = "/";
      paletteIndex = 0;
      renderPalette();
    },
  },
  {
    label: () => "// Search in chats…",
    keepOpen: true,
    run: () => {
      document.getElementById("palette-input").value = "//";
      paletteIndex = 0;
      updateTextSearch();
      renderPalette();
    },
  },
  {
    label: () => "# Blocks\u2026",
    keepOpen: true,
    run: () => {
      document.getElementById("palette-input").value = "#";
      paletteIndex = 0;
      loadBlocks();
      renderPalette();
    },
  },
  { label: () => "New Chat", run: newChat },
  { label: () => "Rename Chat\u2026", keepOpen: true, when: activeSession, run: askNewTitle },
  { label: () => "Delete Chat\u2026", keepOpen: true, when: activeSession, run: askDelete },
  { label: () => "Set Model for This Chat\u2026", keepOpen: true, when: activeSession, run: askModel },
  {
    label: () => `Toggle Web Search (${onOff(state.web.search)})`,
    when: () => state.webSearchAvailable,
    run: () => setWeb(!state.web.search, state.web.fetch),
  },
  {
    label: () => `Toggle Web Fetch (${onOff(state.web.fetch)})`,
    run: () => setWeb(state.web.search, !state.web.fetch),
  },
  {
    label: () => {
      const offline = !state.web.search && !state.web.fetch;
      return `Toggle Offline (${onOff(offline)})`;
    },
    run: () => {
      if (state.web.search || state.web.fetch) setWeb(false, false);
      else setWeb(DEFAULT_WEB.search && state.webSearchAvailable, DEFAULT_WEB.fetch);
    },
  },
  { label: () => "Add Random Words", run: () => addRandomWords(composerInput()) },
  { label: () => "Previous Chat", hint: "Alt+Up", run: () => stepSession(-1) },
  { label: () => "Next Chat", hint: "Alt+Down", run: () => stepSession(1) },
];

function activeSession() {
  return state.sessions.find((s) => s.id === state.activeSessionId) ?? null;
}

// --- Views: a command can take over the input and the list ---

// A view is { placeholder, initial, items(text) }. Escape or running an item leaves it.
let paletteView = null;

function enterView(view) {
  paletteView = view;
  const input = document.getElementById("palette-input");
  input.value = view.initial ?? "";
  input.placeholder = view.placeholder;
  paletteIndex = 0;
  renderPalette();
  input.select();
}

function leaveView() {
  paletteView = null;
  document.getElementById("palette-input").placeholder = "Type a command";
}

function askNewTitle() {
  const session = activeSession();
  enterView({
    placeholder: "New title for this chat",
    initial: session.title ?? "",
    items: (text) => {
      const title = text.trim();
      if (!title) {
        return [{ label: () => "Type a title, then press Enter", keepOpen: true, run: () => {} }];
      }
      return [
        { label: () => `Rename to \u201c${title}\u201d`, run: () => renameSession(session.id, title) },
      ];
    },
  });
}

// The typed id comes first, then the shortlist, then the way back to the default.
function askModel() {
  const session = activeSession();
  const use = (model) => () =>
    setSessionModel(session.id, model).catch(() =>
      addNotice("Could not set the model. Check the id.", { error: true }),
    );
  enterView({
    placeholder: `Model id for this chat (default: ${state.defaultModel})`,
    initial: session.model ?? "",
    items: (text) => {
      const typed = text.trim();
      const rows = [];
      if (typed && typed !== session.model) {
        rows.push({ label: () => `Use “${typed}” for this chat`, run: use(typed) });
      }
      for (const choice of state.modelChoices) {
        if (choice === typed || !choice.toLowerCase().includes(typed.toLowerCase())) continue;
        rows.push({ label: () => choice, hint: "shortlist", run: use(choice) });
      }
      if (session.model) {
        rows.push({ label: () => `Use the default (${state.defaultModel})`, run: use("") });
      }
      if (!rows.length) {
        rows.push({ label: () => "Type a model id, then press Enter", keepOpen: true, run: () => {} });
      }
      return rows;
    },
  });
}

// Cancel is first, so a stray Enter does not delete.
function askDelete() {
  const session = activeSession();
  enterView({
    placeholder: "Delete this chat?",
    items: () => [
      { label: () => "Cancel", run: () => {} },
      {
        label: () => `Delete \u201c${sessionLabel(session)}\u201d and its messages`,
        hint: "cannot be undone",
        run: () =>
          deleteSession(session.id).catch(() =>
            addNotice("Could not delete the chat. If it is still answering, stop it first.", {
              error: true,
            }),
          ),
      },
    ],
  });
}

// --- Blocks ("#" mode) ---

// Loaded when "#" mode opens. Dropped when the palette closes.
let blocksCache = null;

async function loadBlocks() {
  if (blocksCache) return;
  blocksCache = [];
  try {
    blocksCache = (await api("GET", "/api/blocks")).blocks;
  } catch {
    blocksCache = [];
  }
  if (isPaletteOpen()) renderPalette();
}

function blockItem(block) {
  const star = block.starred ? "\u2605 \u00b7 " : "";
  return {
    label: () => block.title,
    hint: `${star}v${block.version} \u00b7 ${recency(block.updated_at)}`,
    run: () => window.open(`/b/${block.id}`, "_blank", "noopener"),
  };
}

function searchBlocks(query) {
  return (blocksCache ?? [])
    .filter((b) => b.title.toLowerCase().includes(query))
    .map(blockItem);
}

function chatItem({ session, match }) {
  return {
    label: () => sessionLabel(session),
    match,
    hint: recency(session.updated_at),
    // Focus the composer, so the user can type in the chat they picked.
    run: () => {
      composerInput().focus();
      return selectSession(session.id);
    },
  };
}

// A message hit: the snippet, then the chat and the message time on the right.
function hitItem(hit) {
  return {
    label: () => hit.snippet,
    match: snippetMatch(hit),
    chat: sessionLabel({ id: hit.session_id, title: hit.session_title }),
    hint: recency(hit.created_at),
    run: () => {
      composerInput().focus();
      return selectSession(hit.session_id, { ord: hit.ord });
    },
  };
}

// Repaint when a search response lands, if "//" mode is still showing.
const textSearch = createTextSearch(() => {
  if (isPaletteOpen() && paletteTextQuery() !== null) renderPalette();
});

function paletteTextQuery() {
  return textQuery(document.getElementById("palette-input").value);
}

// Runs on input changes only. Re-renders must not start new requests.
function updateTextSearch() {
  const query = paletteTextQuery();
  if (query === null) textSearch.reset();
  else textSearch.request(query);
}

// The row shown in place of results in "//" mode.
function textSearchStatus(view) {
  if (view.status === "short") return `Type at least ${MIN_QUERY} characters`;
  if (view.status === "error") return "Search failed";
  if (view.status === "loading") return "Searching…";
  return "No matching messages";
}

// Colour only the matched parts, so the title stays readable.
function renderLabel(el, text, match) {
  if (!match) {
    el.append(text);
    return;
  }
  let pos = 0;
  for (const [start, end] of match.ranges) {
    el.append(text.slice(pos, start));
    const mark = document.createElement("span");
    mark.className = `match-${match.kind}`;
    mark.textContent = text.slice(start, end);
    el.append(mark);
    pos = end;
  }
  el.append(text.slice(pos));
}

let paletteMatches = [];
let paletteIndex = 0;
let paletteReturnFocus = null;

function isPaletteOpen() {
  return !document.getElementById("palette").hidden;
}

function renderPalette() {
  const typed = document.getElementById("palette-input").value;
  const raw = typed.trimStart().toLowerCase();
  const textMode = !paletteView && paletteTextQuery() !== null;
  const chatMode = !paletteView && !textMode && raw.startsWith("/");
  const blockMode = !paletteView && raw.startsWith("#");
  const query = chatMode || blockMode ? raw.slice(1).trim() : raw.trim();
  if (paletteView) paletteMatches = paletteView.items(typed);
  else if (textMode) paletteMatches = textSearch.view.hits.map(hitItem);
  else if (chatMode) paletteMatches = searchChats(state.sessions, query).map(chatItem);
  else if (blockMode) paletteMatches = searchBlocks(query);
  else {
    paletteMatches = COMMANDS.filter(
      (c) => (!c.when || c.when()) && c.label().toLowerCase().includes(query),
    );
  }
  paletteIndex = Math.min(paletteIndex, Math.max(paletteMatches.length - 1, 0));
  const list = document.getElementById("palette-list");
  list.innerHTML = "";
  if (!paletteMatches.length) {
    const li = document.createElement("li");
    li.className = "palette-empty";
    if (textMode) li.textContent = textSearchStatus(textSearch.view);
    else if (blockMode) li.textContent = "No matching blocks";
    else li.textContent = chatMode ? "No matching chats" : "No matching commands";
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
    if (cmd.hint || cmd.chat) {
      const hint = document.createElement("span");
      hint.className = "palette-meta";
      if (cmd.chat) {
        const chat = document.createElement("span");
        chat.className = "palette-chat";
        chat.textContent = cmd.chat;
        hint.append(chat, cmd.hint ? " · " : "");
      }
      hint.append(cmd.hint);
      li.append(hint);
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
  textSearch.reset();
  leaveView();
  blocksCache = null;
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

export function watchPalette() {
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
    if (!paletteView) {
      updateTextSearch();
      if (input.value.trimStart().startsWith("#")) loadBlocks();
    }
    renderPalette();
  });
  document.getElementById("open-palette").addEventListener("click", openPalette);
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      // Alt+arrows switch chats. They must not also move the highlight.
      if (e.altKey || !paletteMatches.length) return;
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
