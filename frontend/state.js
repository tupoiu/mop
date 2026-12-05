// Shared UI state. One object, so every module sees the same values.

export const DEFAULT_WEB = { search: true, fetch: false };

export const state = {
  activeSessionId: null,
  // Last /api/sessions result. The palette's chat search reads it.
  sessions: [],
  // Web tools for the next turn. In memory only: resets on reload.
  web: { ...DEFAULT_WEB },
  // False when the backend has no web search. The switch is then hidden.
  webSearchAvailable: true,
  // From /api/model: the backend, its default model, and the picker's shortlist.
  backend: "",
  defaultModel: "",
  modelChoices: [],
  // Turns in flight: session id -> AbortController.
  turns: new Map(),
  // True while a voice call is on.
  inCall: false,
};
