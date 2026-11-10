// Entry point: wires the composer, the keybinds and the first load.

import { loadModelLine } from "./ally.js";
import { isCheckinOpen, watchCheckins } from "./checkins.js";
import { watchPalette } from "./palette.js";
import {
  createSession,
  historyLoaded,
  loadSessions,
  newChat,
  selectSession,
  sessionIdFromHash,
  stepSession,
  watchSidebarToggle,
} from "./sessions.js";
import { state } from "./state.js";
import { isBusy, stopTurn, streamTurn } from "./stream.js";
import { addUserBubble, watchConversationScroll } from "./transcript.js";
import { watchVoice } from "./voice.js";
import { addRandomWords } from "./words.js";

// While the active chat is answering, the Send button is a Stop button.
function renderComposerBusy() {
  const button = document.getElementById("composer-send");
  const busy = isBusy();
  button.textContent = busy ? "Stop" : "Send";
  button.classList.toggle("stop", busy);
}

// The composer grows with its text, up to the CSS max-height.
function fitComposer() {
  const input = document.getElementById("composer-input");
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight + 2}px`;
}

// Resolves to true when a message was sent.
async function submitComposer() {
  if (isBusy()) {
    stopTurn();
    return false;
  }
  // An open check-in holds the message until it is acknowledged.
  if (isCheckinOpen()) return false;
  const input = document.getElementById("composer-input");
  const content = input.value.trim();
  if (!content) return false;
  if (!state.activeSessionId) await createSession();
  await historyLoaded();
  input.value = "";
  fitComposer();
  addUserBubble(content);
  streamTurn(state.activeSessionId, content, renderComposerBusy);
  return true;
}

// Alt+Up / Alt+Down and Ctrl+PageUp / Ctrl+PageDown move between chats.
// Most browsers keep Ctrl+PageUp/PageDown for their own tabs.
function watchChatKeys() {
  document.addEventListener("keydown", (e) => {
    const alt = e.altKey && !e.ctrlKey && !e.metaKey && !e.shiftKey;
    const ctrl = e.ctrlKey && !e.altKey && !e.metaKey && !e.shiftKey;
    let delta = 0;
    if ((alt && e.key === "ArrowUp") || (ctrl && e.key === "PageUp")) delta = -1;
    if ((alt && e.key === "ArrowDown") || (ctrl && e.key === "PageDown")) delta = 1;
    if (!delta) return;
    e.preventDefault();
    stepSession(delta);
  });
}

async function init() {
  watchConversationScroll();
  watchSidebarToggle();
  watchPalette();
  watchChatKeys();
  watchVoice(submitComposer);
  watchCheckins();
  await loadSessions();
  await loadModelLine();

  document.getElementById("new-chat").addEventListener("click", newChat);
  document.addEventListener("mop:active-session", renderComposerBusy);
  document
    .getElementById("random-words")
    .addEventListener("click", () => addRandomWords(document.getElementById("composer-input")));

  document.getElementById("composer-input").addEventListener("input", fitComposer);
  document.getElementById("composer-input").addEventListener("keydown", (e) => {
    // Enter during IME composition confirms the candidate. It must not send.
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (!isBusy()) submitComposer();
    }
  });

  document.getElementById("composer").addEventListener("submit", (e) => {
    e.preventDefault();
    submitComposer();
  });

  const fromHash = sessionIdFromHash();
  if (fromHash) await selectSession(fromHash);
  // A pasted link or an edited URL changes only the hash. The page does not reload.
  window.addEventListener("hashchange", () => {
    const id = sessionIdFromHash();
    if (id && id !== state.activeSessionId) selectSession(id);
  });
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", init);
}
