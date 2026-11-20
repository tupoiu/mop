// Ally check-ins: one leading question that holds Send until it is acknowledged.
// See specs/ally-checkins/spec.md. The server decides when one is due.

import { api } from "./api.js";
import { state } from "./state.js";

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
  strip().hidden = false;
  document.getElementById("composer-send").disabled = true;
  document.getElementById("checkin-ack").focus();
  // A voice call cannot acknowledge it. The call ends.
  document.dispatchEvent(new CustomEvent("mop:checkin-open"));
}

function hide() {
  open = null;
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

export function watchCheckins() {
  document.getElementById("checkin-ack").addEventListener("click", acknowledge);
  // A reply just ended: the natural pause to ask in.
  document.addEventListener("mop:turn-end", (e) => ask(e.detail));
}
