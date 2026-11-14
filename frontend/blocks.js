// HTML blocks in the conversation. See specs/html-blocks/spec.md.
// A block is untrusted code. It only ever runs inside a sandboxed frame on /b/.
// Its HTML never enters this page's DOM.

import { api } from "./api.js";
import { state } from "./state.js";

const BLOCK_ID = /^[0-9a-f]{12}$/;
// Must not include allow-same-origin: that would give the block mop's origin.
const SANDBOX = "allow-scripts allow-forms allow-modals allow-pointer-lock";

function lowSpecDevice() {
  return navigator.deviceMemory < 4 || navigator.hardwareConcurrency < 4;
}

// The tool result text is model-controlled. Take only fields of the right shape.
export function parseBlockResult(output) {
  if (typeof output !== "string" || !output.startsWith("{")) return null;
  let data;
  try {
    data = JSON.parse(output);
  } catch {
    return null;
  }
  const made = data?.mop_block;
  if (made && BLOCK_ID.test(made.id) && Number.isInteger(made.version) && made.version > 0) {
    return { kind: "block", id: made.id, version: made.version, title: String(made.title ?? "") };
  }
  const asked = data?.mop_block_request;
  if (asked && BLOCK_ID.test(asked.id)) {
    return { kind: "request", id: asked.id, title: String(asked.title ?? "") };
  }
  return null;
}

function button(label, onClick) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = "bar-button";
  b.textContent = label;
  b.addEventListener("click", onClick);
  return b;
}

// --- Block card ---

export function blockCard({ id, version, title }) {
  const card = document.createElement("div");
  card.className = "block-card";
  card.dataset.blockId = id;

  const head = document.createElement("header");
  head.className = "block-head";
  const name = document.createElement("span");
  name.className = "block-title";
  name.textContent = title || "Untitled block";
  const ver = document.createElement("span");
  ver.className = "block-version";
  ver.textContent = `v${version}`;

  const stage = document.createElement("div");
  stage.className = "block-stage";

  function run() {
    const frame = document.createElement("iframe");
    frame.setAttribute("sandbox", SANDBOX);
    frame.setAttribute("loading", "lazy");
    frame.setAttribute("referrerpolicy", "no-referrer");
    frame.title = title || "HTML block";
    // The server gives block HTML to frames only. `frame=1` says so on plain HTTP.
    frame.src = `/b/${id}/v/${version}?frame=1`;
    stage.replaceChildren(frame);
    toggle.textContent = "Stop";
  }

  function stop(message) {
    const idle = document.createElement("div");
    idle.className = "block-idle";
    idle.textContent = message;
    stage.replaceChildren(idle);
    toggle.textContent = "Run";
  }

  const toggle = button("Stop", () => {
    if (stage.querySelector("iframe")) stop("Stopped.");
    else run();
  });
  const reload = button("Reload", run);
  const star = button("Star", async () => {
    const starred = star.getAttribute("aria-pressed") !== "true";
    await api("PUT", `/api/blocks/${id}/star`, { starred });
    setStar(starred);
  });
  function setStar(starred) {
    star.setAttribute("aria-pressed", String(starred));
    star.textContent = starred ? "★ Starred" : "☆ Star";
  }
  setStar(false);

  const open = document.createElement("a");
  open.className = "bar-button";
  open.href = `/b/${id}`;
  open.target = "_blank";
  open.rel = "noopener noreferrer";
  open.textContent = "Open";

  const actions = document.createElement("span");
  actions.className = "block-actions";
  actions.append(star, reload, toggle, open);
  head.append(name, ver, actions);
  card.append(head, stage);

  if (lowSpecDevice()) stop("Not started on this device. Press Run.");
  else run();

  // Star state and newer versions come from the server. The card works without them.
  api("GET", `/api/blocks/${id}`)
    .then((block) => {
      setStar(Boolean(block.starred));
      if (block.version > version) ver.textContent = `v${version} (latest v${block.version})`;
    })
    .catch(() => {});

  return card;
}

// --- "Allow this chat to see it" ---

export function blockRequestCard({ id, title }) {
  const sessionId = state.activeSessionId;
  const card = document.createElement("div");
  card.className = "block-request";
  card.dataset.blockId = id;
  const text = document.createElement("span");
  const shown = title || id;
  text.textContent = `The agent asked to see the block “${shown}” from another chat.`;

  const allow = button("Allow this chat to see it", async () => {
    await api("PUT", `/api/sessions/${sessionId}/grants/${id}`);
    setAllowed(true);
    const input = document.getElementById("composer-input");
    if (!input.value.trim()) input.value = `Allowed: ${shown}.`;
    input.focus();
  });
  function setAllowed(allowed) {
    allow.disabled = allowed;
    allow.textContent = allowed ? "Allowed" : "Allow this chat to see it";
  }

  card.append(text, allow);

  api("GET", `/api/sessions/${sessionId}/grants`)
    .then(({ block_ids }) => setAllowed(block_ids.includes(id)))
    .catch(() => {});

  return card;
}
