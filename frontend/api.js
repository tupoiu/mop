import { state } from "./state.js";

export const LOGGED_OUT = "Logged out. Reload the page to log in again.";

// Every request to the app goes through here.
// With this header, Authelia answers 401 when the login has ended. Without it, Authelia
// redirects to its login page on another origin, and fetch cannot follow that.
export function request(path, init = {}) {
  return fetch(path, {
    ...init,
    credentials: "include",
    headers: { "X-Requested-With": "XMLHttpRequest", ...init.headers },
  });
}

// Set once a turn or a call has said "Logged out". The user then reloads.
let told = false;

// True when the login has ended. The page then reloads, and the reload goes to the
// login page. While a turn or a call is running, the caller says "Logged out" instead.
// The page then waits for the user, so the message they sent stays on screen.
export function loggedOut(resp) {
  if (resp.status !== 401) return false;
  if (state.turns.size > 0 || state.inCall) told = true;
  else if (!told) location.reload();
  return true;
}

export async function api(method, path, body) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const resp = await request(path, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (loggedOut(resp)) throw new Error(LOGGED_OUT);
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  // 204 has no body to parse.
  return resp.status === 204 ? null : resp.json();
}
