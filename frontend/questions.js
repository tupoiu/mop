// Marked questions: a small panel after the reply it follows.
// See specs/marked-questions/spec.md. Model text is untrusted: textContent only.

import { api } from "./api.js";
import { state } from "./state.js";
import { scrollToBottom } from "./transcript.js";

const POLL_MS = 2000;
const POLL_LIMIT_MS = 60000;

const VERDICT_TEXT = {
  partly: "Partly right.",
  wrong: "Not quite.",
};

// Questions the user hid. They stay hidden until the page reloads.
const dismissed = new Set();

function conv() {
  return document.getElementById("conversation");
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(label, className, onClick) {
  const b = el("button", `bar-button ${className}`, label);
  b.type = "button";
  if (onClick) b.addEventListener("click", onClick);
  return b;
}

function isDrawn(id) {
  return conv().querySelector(`[data-question-id="${Number(id)}"]`) !== null;
}

// --- Discuss ---

function discussText(q) {
  const verdict = q.verdict ? ` (marked ${q.verdict})` : "";
  return [
    `Question: ${q.question}`,
    `My answer: ${q.user_answer}${verdict}`,
    `Answer: ${q.answer}`,
  ].join("\n");
}

// The composer gets the text. Nothing is sent until the user sends it.
function discuss(q) {
  const input = document.getElementById("composer-input");
  const text = discussText(q);
  input.value = input.value.trim() ? `${input.value}\n\n${text}` : text;
  input.dispatchEvent(new Event("input"));
  input.focus();
}

// --- Panel ---

function showMarked(panel, q) {
  for (const control of panel.querySelectorAll(".question-body button, .question-body input")) {
    control.disabled = true;
  }
  for (const option of panel.querySelectorAll(".question-option")) {
    const chosen = option.dataset.option === q.user_answer;
    option.classList.toggle("chosen", chosen);
    option.setAttribute("aria-pressed", String(chosen));
  }
  const input = panel.querySelector(".question-input");
  if (input) input.value = q.user_answer;

  const result = panel.querySelector(".question-result");
  result.replaceChildren();
  if (q.verdict === "correct") {
    const tick = el("span", "question-verdict correct", "✓");
    tick.setAttribute("aria-label", "Correct");
    result.append(tick);
  } else {
    const verdict = q.verdict
      ? el("p", `question-verdict ${q.verdict}`, VERDICT_TEXT[q.verdict] ?? "")
      : el("p", "question-verdict", "Not marked. Compare with the answer.");
    result.append(verdict);
    if (q.feedback) result.append(el("p", "question-feedback", q.feedback));
    result.append(el("p", "question-answer", `Answer: ${q.answer ?? ""}`));
    if (q.explanation) result.append(el("p", "question-explanation", q.explanation));
  }
  const actions = panel.querySelector(".question-actions");
  actions.replaceChildren(button("Discuss", "question-discuss", () => discuss(q)));
}

function questionPanel(q) {
  const panel = el("section", "question-panel");
  panel.dataset.questionId = String(q.id);
  panel.setAttribute("aria-label", "Marked question");

  const head = el("header", "question-head");
  head.append(el("span", "question-label", "Question"));
  const dismiss = button("×", "question-dismiss", () => {
    dismissed.add(q.id);
    panel.remove();
  });
  dismiss.setAttribute("aria-label", "Dismiss question");
  dismiss.title = "Hide this question";
  head.append(dismiss);

  const body = el("div", "question-body");
  const result = el("div", "question-result");
  result.setAttribute("aria-live", "polite");
  panel.append(head, el("p", "question-text", q.question), body, result);
  panel.append(el("div", "question-actions"));

  async function submit(answer, controls) {
    for (const c of controls) c.disabled = true;
    try {
      showMarked(panel, await api("POST", `/api/questions/${q.id}/answer`, { answer }));
    } catch (err) {
      for (const c of controls) c.disabled = false;
      result.replaceChildren(el("p", "question-error", `Could not send the answer: ${err.message}`));
    }
  }

  if (Array.isArray(q.options)) {
    body.classList.add("question-options");
    const options = q.options.map((option) => {
      const b = button(String(option), "question-option", () => submit(option, options));
      b.dataset.option = option;
      return b;
    });
    body.append(...options);
  } else {
    const form = el("form", "question-form");
    const input = el("input", "question-input");
    input.type = "text";
    input.maxLength = 2000;
    input.placeholder = "Your answer";
    input.setAttribute("aria-label", "Your answer");
    const send = el("button", "bar-button question-send", "Answer");
    send.type = "submit";
    form.append(input, send);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const answer = input.value.trim();
      if (answer) submit(answer, [input, send]);
    });
    body.append(form);
  }

  if (q.user_answer != null) showMarked(panel, q);
  return panel;
}

// After the row with data-ord == after_ord. Live rows have no ord: then at the end.
function insertPanel(panel, afterOrd) {
  let anchor = conv().querySelector(`:scope > [data-ord="${Number(afterOrd)}"]`);
  if (!anchor) {
    conv().appendChild(panel);
    return;
  }
  while (anchor.nextElementSibling?.classList.contains("question-panel")) {
    anchor = anchor.nextElementSibling;
  }
  anchor.after(panel);
}

// --- Loading ---

// The chat's questions, or null on failure. Never rejects.
export async function fetchQuestions(sessionId) {
  try {
    const { questions } = await api("GET", `/api/sessions/${sessionId}/questions`);
    return questions;
  } catch {
    return null;
  }
}

// Draws the ones not on screen yet. Returns how many it drew.
export function drawQuestions(sessionId, questions) {
  if (!questions || state.activeSessionId !== sessionId) return 0;
  let added = 0;
  for (const q of questions) {
    if (dismissed.has(q.id) || isDrawn(q.id)) continue;
    insertPanel(questionPanel(q), q.after_ord);
    added += 1;
  }
  if (added) scrollToBottom();
  return added;
}

// --- Waiting for a new question ---

let poll = null;

export function stopQuestionPoll() {
  if (!poll) return;
  clearTimeout(poll.timer);
  document.removeEventListener("mop:active-session", poll.onSwitch);
  poll = null;
}

// Polls until a new question appears, the time limit passes or the user leaves the chat.
export function watchForQuestion(sessionId) {
  stopQuestionPoll();
  const deadline = Date.now() + POLL_LIMIT_MS;
  const current = {
    timer: null,
    onSwitch: () => {
      if (state.activeSessionId !== sessionId) stopQuestionPoll();
    },
  };
  poll = current;
  document.addEventListener("mop:active-session", current.onSwitch);

  async function tick() {
    const questions = await fetchQuestions(sessionId);
    if (poll !== current) return;
    if (drawQuestions(sessionId, questions) > 0 || Date.now() + POLL_MS > deadline) {
      stopQuestionPoll();
      return;
    }
    current.timer = setTimeout(tick, POLL_MS);
  }
  current.timer = setTimeout(tick, POLL_MS);
}
