// The conversation pane. History and live streaming go through the same
// functions, so a reloaded chat looks like it did while it streamed.

import { blockCard, blockRequestCard, parseBlockResult } from "./blocks.js";
import { renderMarkdown } from "./markdown.js";

function conv() {
  return document.getElementById("conversation");
}

// --- Scrolling ---

// Auto-scroll only while the user is parked at the bottom; if they have
// scrolled up to read, new content must not yank them back down.
let stickToBottom = true;
const STICK_THRESHOLD_PX = 8;

function isAtBottom(el) {
  return el.scrollHeight - el.scrollTop - el.clientHeight <= STICK_THRESHOLD_PX;
}

export function watchConversationScroll() {
  const el = conv();
  if (!el) return;
  el.addEventListener("scroll", () => {
    stickToBottom = isAtBottom(el);
  });
}

export function scrollToBottom({ force = false } = {}) {
  const el = conv();
  if (!force && !stickToBottom) return;
  el.scrollTop = el.scrollHeight;
  stickToBottom = true;
}

// --- Assistant text ---

// The assistant bubble that still receives text, and its raw Markdown.
// A tool block or a new user message closes it. The next text opens a new one.
let open = null;
let renderQueued = false;

function flushOpen() {
  renderQueued = false;
  if (!open) return;
  renderMarkdown(open.el, open.text);
  scrollToBottom();
}

function closeOpen() {
  if (open && renderQueued) flushOpen();
  open = null;
}

// Streamed fragments re-render the whole bubble, at most once per frame.
export function appendAssistantText(text) {
  if (!text) return;
  clearPending();
  if (!open) {
    const el = document.createElement("div");
    el.className = "bubble assistant";
    conv().appendChild(el);
    open = { el, text: "" };
  }
  open.text += text;
  if (!renderQueued) {
    renderQueued = true;
    requestAnimationFrame(flushOpen);
  }
}

// --- Other rows ---

export function addUserBubble(text) {
  closeOpen();
  const div = document.createElement("div");
  div.className = "bubble user";
  div.textContent = text;
  conv().appendChild(div);
  scrollToBottom({ force: true });
}

function addToolBlock(summaryText, bodyText) {
  closeOpen();
  clearPending();
  const details = document.createElement("details");
  details.className = "tool-block";
  const summary = document.createElement("summary");
  summary.textContent = summaryText;
  details.appendChild(summary);
  const pre = document.createElement("pre");
  pre.textContent = bodyText;
  details.appendChild(pre);
  conv().appendChild(details);
  scrollToBottom();
}

// Local MCP tools are shown by their short name.
export function addToolCall(name, input) {
  const short = String(name ?? "").replace(/^mcp__local__/, "");
  addToolBlock(`Tool: ${short}`, JSON.stringify(input, null, 2));
}

// A block tool's result is drawn as the block itself, or as its Allow prompt.
export function addToolResult(output, isError) {
  const block = isError ? null : parseBlockResult(output);
  if (!block) {
    addToolBlock(`Result${isError ? " (error)" : ""}`, output ?? "");
    return;
  }
  closeOpen();
  clearPending();
  conv().appendChild(block.kind === "block" ? blockCard(block) : blockRequestCard(block));
  scrollToBottom();
}

export function addNotice(text, { error = false } = {}) {
  closeOpen();
  clearPending();
  const div = document.createElement("div");
  div.className = error ? "notice error" : "notice";
  div.textContent = text;
  conv().appendChild(div);
  scrollToBottom();
}

// --- Waiting indicator ---

let pending = null;

export function showPending() {
  clearPending();
  pending = document.createElement("div");
  pending.className = "bubble assistant pending";
  pending.setAttribute("aria-label", "Waiting for the reply");
  pending.textContent = "…";
  conv().appendChild(pending);
  scrollToBottom({ force: true });
}

export function clearPending() {
  if (pending) pending.remove();
  pending = null;
}

// --- Whole-transcript operations ---

export function endTurn() {
  closeOpen();
  clearPending();
}

export function clearTranscript() {
  endTurn();
  conv().innerHTML = "";
}

function parseContent(msg) {
  try {
    return JSON.parse(msg.content_json) ?? {};
  } catch {
    return {};
  }
}

// Rows are keyed on kind first. A tool_result has role "user" but is not a user bubble.
export function renderHistory(messages) {
  clearTranscript();
  for (const [i, msg] of messages.entries()) {
    const rowsBefore = conv().childElementCount;
    const content = parseContent(msg);
    if (msg.kind === "tool_call") addToolCall(content.name, content.input);
    else if (msg.kind === "tool_result") addToolResult(content.output, content.is_error);
    else if (msg.kind === "error") addNotice(`Error: ${content.message ?? ""}`, { error: true });
    else if (msg.role === "user") addUserBubble(content.text || "");
    else appendAssistantText(content.text || "");
    // Each stored assistant row is its own bubble.
    if (msg.kind === "text" && msg.role === "assistant") closeOpen();
    // Text search finds the row by its ord. Empty text adds no row.
    if (conv().childElementCount > rowsBefore) conv().lastElementChild.dataset.ord = msg.ord;
    // A reply that was stopped mid-sentence says so. An error row says it better.
    if (content.partial && messages[i + 1]?.kind !== "error") addNotice("Stopped.");
  }
  endTurn();
  scrollToBottom({ force: true });
}
