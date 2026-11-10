// The chat list, the active chat, and the mobile sidebar drawer.

import { renderModelLine, resetAllyPanel, showUsage } from "./ally.js";
import { api } from "./api.js";
import { drawQuestions, fetchQuestions } from "./questions.js";
import { state } from "./state.js";
import { clearTranscript, renderHistory } from "./transcript.js";

export function sessionLabel(session) {
  return session.title || session.id.slice(0, 8);
}

// The hash holds the open chat, so a reload or a shared link reopens it.
function setHash(sessionId) {
  history.replaceState(null, "", sessionId ? `#${sessionId}` : location.pathname);
}

export function sessionIdFromHash() {
  const id = location.hash.slice(1);
  return state.sessions.some((s) => s.id === id) ? id : null;
}

// Tells the composer that the active chat changed.
function announceActive() {
  // The token readout is about the last turn of the chat that was open.
  showUsage(null);
  document.dispatchEvent(new CustomEvent("mop:active-session"));
}

function markActive() {
  document.querySelectorAll("#session-list li").forEach((li) => {
    li.classList.toggle("active", li.dataset.sessionId === state.activeSessionId);
  });
}

export async function loadSessions() {
  const { sessions } = await api("GET", "/api/sessions");
  state.sessions = sessions;
  const list = document.getElementById("session-list");
  list.innerHTML = "";
  for (const s of sessions) {
    const li = document.createElement("li");
    li.textContent = sessionLabel(s);
    li.dataset.sessionId = s.id;
    li.addEventListener("click", () => selectSession(s.id));
    list.appendChild(li);
  }
  markActive();
  // The statusline names the open chat's model, which lives in this list.
  renderModelLine();
}

const REVEAL_MS = 2000;

// Scroll a history row to the middle and flash it. Text search uses this.
function revealMessage(ord) {
  const row = document.querySelector(`#conversation [data-ord="${CSS.escape(String(ord))}"]`);
  if (!row) return;
  row.scrollIntoView({ block: "center" });
  row.classList.add("search-hit");
  setTimeout(() => row.classList.remove("search-hit"), REVEAL_MS);
}

// `ord`, if given, is a message to scroll to once the history is drawn.
// The history load in flight. A message sent now must wait for it,
// or the stored rows would be drawn over the new bubble.
let loading = Promise.resolve();

export function historyLoaded() {
  return loading;
}

export function selectSession(sessionId, options) {
  loading = openSession(sessionId, options).catch(() => {});
  return loading;
}

async function openSession(sessionId, { ord } = {}) {
  state.activeSessionId = sessionId;
  setHash(sessionId);
  announceActive();
  closeSidebar();
  markActive();
  resetAllyPanel();
  const questions = fetchQuestions(sessionId);
  const { messages } = await api("GET", `/api/sessions/${sessionId}/messages`);
  // A slow response must not paint over a chat the user has since switched to.
  if (state.activeSessionId !== sessionId) return;
  renderHistory(messages);
  drawQuestions(sessionId, await questions);
  if (ord !== undefined) revealMessage(ord);
}

// Create the chat on the server and make it the active one.
export async function createSession() {
  const session = await api("POST", "/api/sessions", {});
  state.activeSessionId = session.id;
  setHash(session.id);
  announceActive();
  await loadSessions();
  return session;
}

export async function newChat() {
  document.getElementById("composer-input").focus();
  await createSession();
  clearTranscript();
  resetAllyPanel();
  closeSidebar();
}

export async function renameSession(sessionId, title) {
  await api("PATCH", `/api/sessions/${sessionId}`, { title });
  await loadSessions();
}

// An empty model returns the chat to the backend's default.
export async function setSessionModel(sessionId, model) {
  await api("PATCH", `/api/sessions/${sessionId}`, { model });
  await loadSessions();
}

// Deleting the open chat leaves the pane empty, with no chat selected.
export async function deleteSession(sessionId) {
  await api("DELETE", `/api/sessions/${sessionId}`);
  if (state.activeSessionId === sessionId) {
    state.activeSessionId = null;
    setHash(null);
    announceActive();
    clearTranscript();
    resetAllyPanel();
  }
  await loadSessions();
}

// Move to the chat above (-1) or below (+1) the active one in the sidebar.
export async function stepSession(delta) {
  const sessions = state.sessions;
  if (!sessions.length) return;
  const at = sessions.findIndex((s) => s.id === state.activeSessionId);
  const next = at < 0 ? (delta > 0 ? 0 : sessions.length - 1) : at + delta;
  if (next < 0 || next >= sessions.length) return;
  await selectSession(sessions[next].id);
  const li = document.querySelector("#session-list li.active");
  if (li) li.scrollIntoView({ block: "nearest" });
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

export function closeSidebar() {
  setSidebarOpen(false);
}

export function watchSidebarToggle() {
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
