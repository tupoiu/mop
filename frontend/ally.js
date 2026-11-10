// Model statusline and the Ally summary panel (ephemeral; never persisted).

import { api } from "./api.js";
import { state } from "./state.js";

// --- Model statusline ---

// The open chat's own model, or the backend's default.
function modelText() {
  if (!state.backend) return "";
  const chat = state.sessions.find((s) => s.id === state.activeSessionId);
  return `${state.backend} · ${chat?.model || state.defaultModel}`;
}

function webLabel() {
  const on = [];
  if (state.web.search) on.push("search");
  if (state.web.fetch) on.push("fetch");
  return on.length ? `web: ${on.join("+")}` : "offline";
}

export function renderModelLine() {
  const line = document.getElementById("model-line");
  if (!line) return;
  line.textContent = [modelText(), usageText, webLabel()].filter(Boolean).join(" · ");
}

// --- Token use of the last turn ---

let usageText = "";

function compact(n) {
  return n < 1000 ? String(n) : `${(n / 1000).toFixed(1)}k`;
}

// Both backends report tokens, under different names. Cost comes from OpenRouter only.
export function usageSummary(usage) {
  const u = usage ?? {};
  const cached = (u.cache_read_input_tokens ?? 0) + (u.cache_creation_input_tokens ?? 0);
  const input = u.prompt_tokens ?? (u.input_tokens !== undefined ? u.input_tokens + cached : null);
  const output = u.completion_tokens ?? u.output_tokens ?? null;
  if (input === null && output === null) return "";
  const parts = [`${compact(input ?? 0)} in / ${compact(output ?? 0)} out`];
  if (typeof u.cost === "number" && u.cost > 0) parts.push("$" + u.cost.toFixed(4));
  return parts.join(" ");
}

export function showUsage(usage) {
  usageText = usageSummary(usage);
  renderModelLine();
}

export async function loadModelLine() {
  renderModelLine();
  let info;
  try {
    info = await api("GET", "/api/model");
  } catch {
    return; // Statusline is informational; a failure leaves the model part blank.
  }
  state.backend = info.backend;
  state.defaultModel = info.model;
  state.modelChoices = info.model_choices ?? [];
  // An older server does not say. Assume search works, as it always did.
  if (info.web_search === false) {
    state.webSearchAvailable = false;
    state.web.search = false;
  }
  renderModelLine();
  const ally = document.getElementById("ally-model");
  if (ally) ally.textContent = info.ally_model;
}

// --- Ally panel ---

function setText(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

function setWarning(on) {
  const panel = document.getElementById("ally-panel");
  if (panel) panel.classList.toggle("warning", on);
  const warning = document.getElementById("ally-warning");
  if (warning) warning.hidden = !on;
}

function allyLengthString(data) {
  const agent = data.agent_words ?? "";
  const user = data.user_words ?? "";
  const messages = data.message_count ?? "";
  return `${agent}/${user}W (A/U), ${messages}M`;
}

export function resetAllyPanel() {
  for (const id of ["ally-topic", "ally-class", "ally-time", "ally-length"]) setText(id, "");
  setWarning(false);
}

export function applyAllyMetrics(data) {
  setText("ally-length", allyLengthString(data));
  setText("ally-time", data.uk_time ?? "");
}

export function applyAllySummary(data) {
  setText("ally-topic", data.topic ?? "");
  setText("ally-class", data.classification ?? "");
  applyAllyMetrics(data);
  setWarning(Boolean(data.warning));
}
