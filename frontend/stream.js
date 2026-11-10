// One turn: POST the message, then consume the SSE reply.
// fetch + ReadableStream, because native EventSource cannot POST a body.

import { applyAllyMetrics, applyAllySummary, showUsage } from "./ally.js";
import { watchForQuestion } from "./questions.js";
import { loadSessions, selectSession } from "./sessions.js";
import { state } from "./state.js";
import {
  addNotice,
  addToolCall,
  addToolResult,
  appendAssistantText,
  endTurn,
  showPending,
} from "./transcript.js";

export function parseSSEBlock(block) {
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

async function* sseEvents(body) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop(); // retain incomplete trailing chunk
      for (const block of parts) {
        if (!block.trim()) continue;
        const event = parseSSEBlock(block);
        if (event) yield event;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

const HANDLERS = {
  text: (data) => appendAssistantText(data.text),
  tool_call: (data) => addToolCall(data.name, data.input),
  tool_result: (data) => addToolResult(data.output, data.is_error),
  ally_metrics: applyAllyMetrics,
  ally_summary: applyAllySummary,
  error: (data) => addNotice(`Error: ${data.message}`, { error: true }),
};

export function isBusy(sessionId = state.activeSessionId) {
  return state.turns.has(sessionId);
}

export function stopTurn(sessionId = state.activeSessionId) {
  const controller = state.turns.get(sessionId);
  if (controller) controller.abort();
}

// `onBusyChange` lets the composer swap Send for Stop.
export async function streamTurn(sessionId, userContent, onBusyChange = () => {}) {
  const controller = new AbortController();
  state.turns.set(sessionId, controller);
  onBusyChange();
  showPending();
  // Paint only while this chat is on screen. The turn itself runs to the end.
  const visible = () => state.activeSessionId === sessionId;
  // Any chat switch redraws the pane from stored rows. Streamed text is then missing.
  let redrawn = false;
  const onSwitch = () => (redrawn = true);
  // The server is writing a marked question for this chat.
  let questionPending = false;
  document.addEventListener("mop:active-session", onSwitch);

  try {
    const resp = await fetch(`/api/sessions/${sessionId}/messages`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        content: userContent,
        web_search: state.web.search,
        web_fetch: state.web.fetch,
      }),
      signal: controller.signal,
    });
    if (resp.status === 409) {
      addNotice("This chat is still answering. Wait for it to finish, then send again.", {
        error: true,
      });
      return;
    }
    if (!resp.ok) {
      addNotice(`Error: HTTP ${resp.status}`, { error: true });
      return;
    }
    for await (const { type, data } of sseEvents(resp.body)) {
      if (!visible()) continue;
      if (type === "done") {
        questionPending = Boolean(data.question_pending);
        showUsage(data.usage);
        break;
      }
      const handle = HANDLERS[type];
      if (handle) handle(data);
      // Voice mode speaks the reply as it arrives.
      if (type === "text") {
        document.dispatchEvent(new CustomEvent("mop:assistant-text", { detail: data.text }));
      }
      if (type === "error") break;
    }
  } catch (err) {
    if (!visible()) return;
    if (err.name === "AbortError") addNotice("Stopped.");
    else addNotice(`Error: ${err.message}`, { error: true });
  } finally {
    document.removeEventListener("mop:active-session", onSwitch);
    state.turns.delete(sessionId);
    onBusyChange();
    document.dispatchEvent(new CustomEvent("mop:turn-end", { detail: sessionId }));
    if (visible()) {
      endTurn();
      if (redrawn) await selectSession(sessionId);
      if (questionPending && visible()) watchForQuestion(sessionId);
    }
    await loadSessions().catch(() => {});
  }
}
