// Command palette: Ctrl+Shift+P. See specs/command-palette/spec.md.

import { renderModelLine } from "./ally.js";
import { recency, searchChats } from "./chat-search.js";
import { newChat, selectSession, sessionLabel, stepSession } from "./sessions.js";
import { DEFAULT_WEB, state } from "./state.js";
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
  { label: () => "New Chat", run: newChat },
  {
    label: () => `Toggle Web Search (${onOff(state.web.search)})`,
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
      else setWeb(DEFAULT_WEB.search, DEFAULT_WEB.fetch);
    },
  },
  { label: () => "Add Random Words", run: () => addRandomWords(composerInput()) },
  { label: () => "Previous Chat", hint: "Alt+Up", run: () => stepSession(-1) },
  { label: () => "Next Chat", hint: "Alt+Down", run: () => stepSession(1) },
];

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
  const raw = document.getElementById("palette-input").value.trimStart().toLowerCase();
  const chatMode = raw.startsWith("/");
  const query = chatMode ? raw.slice(1).trim() : raw.trim();
  paletteMatches = chatMode
    ? searchChats(state.sessions, query).map(chatItem)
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
    if (cmd.hint) {
      const hint = document.createElement("span");
      hint.className = "palette-meta";
      hint.textContent = cmd.hint;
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
    renderPalette();
  });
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
