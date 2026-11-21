// Ally check-ins: one leading question that holds Send until it is acknowledged.
// See specs/ally-checkins/spec.md. The server decides when one is due.

import { api } from "./api.js";
import { state } from "./state.js";

const MUTE_MS = 5 * 60 * 1000;

// The check-in on screen: { sessionId, kind }, or null.
let open = null;

export function isCheckinOpen() {
  return open !== null;
}

function strip() {
  return document.getElementById("checkin");
}

function show(sessionId, checkin) {
  open = { sessionId, kind: checkin.kind };
  document.getElementById("checkin-question").textContent = checkin.question;
  document.getElementById("checkin-mute").hidden = !checkin.can_mute;
  strip().hidden = false;
  document.getElementById("composer-send").disabled = true;
  document.getElementById("checkin-ack").focus();
  // A voice call gives the user time to answer it. See voice.js.
  document.dispatchEvent(new CustomEvent("mop:checkin-open"));
}

function hide() {
  open = null;
  document.dispatchEvent(new CustomEvent("mop:checkin-close"));
  strip().hidden = true;
  document.getElementById("composer-send").disabled = false;
}

async function ask(sessionId) {
  if (open || !sessionId) return;
  let due;
  try {
    due = (await api("GET", `/api/sessions/${sessionId}/checkin`)).checkin;
  } catch {
    return; // A failed check-in never blocks the chat.
  }
  if (due && !open && state.activeSessionId === sessionId) show(sessionId, due);
}

async function acknowledge() {
  const { sessionId, kind } = open;
  hide();
  document.getElementById("composer-input").focus();
  try {
    await api("POST", `/api/sessions/${sessionId}/checkin/${kind}/ack`);
  } catch {
    // Not stored: the question comes back after the next turn.
  }
}

// Hide the question for 5 minutes. The server allows this once per check-in.
async function mute() {
  const { sessionId, kind } = open;
  hide();
  document.getElementById("composer-input").focus();
  try {
    await api("POST", `/api/sessions/${sessionId}/checkin/${kind}/mute`);
  } catch {
    return; // Not stored: the question comes back after the next turn.
  }
  setTimeout(() => {
    if (state.activeSessionId === sessionId) ask(sessionId);
  }, MUTE_MS);
}

export function watchCheckins() {
  document.getElementById("checkin-ack").addEventListener("click", acknowledge);
  document.getElementById("checkin-mute").addEventListener("click", mute);
  // A reply just ended: the natural pause to ask in.
  document.addEventListener("mop:turn-end", (e) => ask(e.detail));
}
