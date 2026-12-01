// Live voice call. See specs/voice/spec.md.
// The server runs the call: a fast voice agent (Roylance) with text agents behind it.
// This page is its ears and mouth. Speech in: the browser's SpeechRecognition.
// Speech out: speechSynthesis. What is heard is posted. What to say arrives on a stream.

import { showUsage } from "./ally.js";
import { isCheckinOpen } from "./checkins.js";
import { watchForQuestion } from "./questions.js";
import { createSession, historyLoaded, loadSessions } from "./sessions.js";
import { state } from "./state.js";
import { handleTurnEvent, sseEvents } from "./stream.js";
import { addNotice, addUserBubble, endTurn, showPending } from "./transcript.js";

const Recognition =
  typeof window !== "undefined" && (window.SpeechRecognition || window.webkitSpeechRecognition);

// After speech ends, the next snippet may be on its way. Wait this long to open the microphone.
const LISTEN_DELAY_MS = 250;
// A voice that never reports the end of its speech is stopped after this long.
const SPEECH_BASE_MS = 4000;
const SPEECH_MS_PER_CHAR = 120;
// Default voices talk at about 150 words a minute. People talk at 170 to 210.
const SPEECH_RATE = 1.3;
// While the page still hears words, it says so this often. The server times out silent speech.
const HEARING_REPEAT_MS = 10000;
const LOG_LIMIT = 300;
const DUPLEX_KEY = "mop-voice-duplex";
// A check-in that opens during a call ends the call if it is not answered in time.
const CHECKIN_ANSWER_MS = 120_000;
// Chrome's recogniser sends audio to Google. A failed request is retried after this long.
// A lost microphone ("audio-capture") is retried the same way.
const RETRY_MS = 1000;
// This many failures in a row, with no words between, end the call.
const FAILURES_MAX = 3;
const RETRIED_ERRORS = new Set(["network", "audio-capture"]);

// Markdown is for the eye. Speech gets the words only.
export function speakable(markdown) {
  return markdown
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/[*_~|]/g, "")
    .replace(/[ \t]+/g, " ")
    .trim();
}

function stored(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function store(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private windows may refuse. The option then lasts for the page.
  }
}

// --- The call panel: state, caption, agents, log ---

function createPanel() {
  const panel = document.getElementById("voice-panel");
  const stateLine = document.getElementById("voice-state");
  const caption = document.getElementById("voice-caption");
  const latency = document.getElementById("voice-latency");
  const agents = document.getElementById("voice-agents");
  const log = document.getElementById("voice-log-list");
  const LABELS = {
    connecting: "connecting…",
    listening: "listening",
    hearing: "hearing you…",
    speaking: "Roylance is speaking",
    working: "working…",
  };

  function chip(name) {
    for (const li of agents.children) if (li.dataset.name === name) return li;
    const li = document.createElement("li");
    li.dataset.name = name;
    li.textContent = name;
    agents.appendChild(li);
    return li;
  }

  function addLog(event) {
    const li = document.createElement("li");
    li.dataset.kind = event.kind === "error" ? "error" : event.kind.startsWith("say") ? "say" : "";
    const what = event.role && event.kind === "chat" ? event.role : event.kind;
    li.textContent = `${event.t.toFixed(1).padStart(6)}  ${event.actor}  ${what}: ${event.text}`;
    log.appendChild(li);
    while (log.childElementCount > LOG_LIMIT) log.firstElementChild.remove();
    log.scrollTop = log.scrollHeight;
  }

  return {
    show() {
      agents.innerHTML = "";
      log.innerHTML = "";
      caption.textContent = "";
      latency.textContent = "";
      panel.hidden = false;
    },
    hide() {
      panel.hidden = true;
    },
    setState(name) {
      panel.dataset.state = name;
      stateLine.textContent = LABELS[name];
    },
    caption(who, text) {
      caption.dataset.who = who;
      caption.textContent = who === "user" ? `You: ${text}` : text;
    },
    latency(seconds) {
      latency.textContent = `first word ${seconds.toFixed(1)} s`;
    },
    trace(event) {
      if (event.state && event.actor !== "Engine") chip(event.actor).dataset.state = event.state;
      // A failed model call is otherwise only silence.
      if (event.kind === "error") this.caption("error", `A model call failed: ${event.text}`);
      addLog(event);
    },
    anyoneWorking() {
      return Array.from(agents.children).some((li) => li.dataset.state === "working");
    },
  };
}

// --- Voice mode ---

export function watchVoice() {
  const button = document.getElementById("voice-toggle");
  if (!button) return;
  if (!Recognition || !("speechSynthesis" in window)) {
    button.hidden = true;
    return;
  }
  const duplex = document.getElementById("voice-duplex");
  // On unless turned off: most calls are made with headphones.
  duplex.checked = stored(DUPLEX_KEY) !== "off";
  duplex.addEventListener("change", () => store(DUPLEX_KEY, duplex.checked ? "on" : "off"));
  const panel = createPanel();

  // The call that is on: { id, sessionId, abort }. `id` arrives on the stream.
  let call = null;
  let recognition = null;
  // The snippet being spoken: { snippet, text, chars, utterance }.
  let speaking = null;
  // speech_start was sent and the utterance has not been.
  let userSpeaking = false;
  let listenTimer = null;
  // The chat turn whose events were drawn last.
  let drawnTurn = null;
  let failures = 0;
  let checkinTimer = null;
  let speechTimer = null;
  let floorTakenAt = 0;
  let starting = false;
  // Input is posted one request at a time, so it arrives in order.
  let sending = Promise.resolve();

  function post(body, to = call) {
    if (!to || !to.id) return;
    sending = sending
      .then(() =>
        fetch(`/api/voice/${to.id}/input`, {
          method: "POST",
          credentials: "include",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
      )
      .catch(() => {});
  }

  function render() {
    button.textContent = call ? "end call" : "voice";
    button.setAttribute("aria-pressed", String(Boolean(call)));
    if (!call) return;
    if (!call.id) panel.setState("connecting");
    else if (speaking) panel.setState("speaking");
    else if (userSpeaking) panel.setState("hearing");
    else if (panel.anyoneWorking()) panel.setState("working");
    else panel.setState("listening");
  }

  // --- Speech out ---

  // Stop the speech. Returns the part the user heard, or null when the voice does not tell.
  function cutSpeech() {
    if (!speaking) return null;
    const cut = speaking;
    speaking = null;
    clearTimeout(speechTimer);
    speechSynthesis.cancel();
    return cut.chars === null ? null : cut.text.slice(0, cut.chars).trim();
  }

  function say({ snippet, text }) {
    // The user started to talk as this was sent. The server drops it too.
    if (userSpeaking) return;
    clearTimeout(listenTimer);
    // Without headphones the microphone would hear the speech.
    if (!duplex.checked) stopListening();
    const utterance = new SpeechSynthesisUtterance(speakable(text));
    utterance.rate = SPEECH_RATE;
    // Chrome drops the events of an utterance that is garbage collected. Hold it.
    const mine = { snippet, text: utterance.text, chars: null, utterance };
    speaking = mine;
    utterance.onboundary = (e) => {
      mine.chars = e.charIndex;
    };
    const ended = () => {
      if (speaking !== mine) return;
      speaking = null;
      clearTimeout(speechTimer);
      post({ type: "spoken", snippet });
      render();
      listenTimer = setTimeout(listen, LISTEN_DELAY_MS);
    };
    utterance.onend = utterance.onerror = ended;
    panel.caption("roylance", utterance.text);
    speechSynthesis.speak(utterance);
    // Some voices stall and never report the end. The call must not hang on them.
    speechTimer = setTimeout(() => {
      if (speaking !== mine) return;
      speechSynthesis.cancel();
      ended();
    }, SPEECH_BASE_MS + utterance.text.length * SPEECH_MS_PER_CHAR);
    render();
  }

  // The user wants the floor: by key or button, or by talking with headphones on.
  function takeFloor() {
    userSpeaking = true;
    floorTakenAt = Date.now();
    post({ type: "speech_start", text: cutSpeech() });
    render();
  }

  // --- Speech in ---

  function stopListening() {
    if (!recognition) return;
    const stopped = recognition;
    recognition = null;
    stopped.abort();
  }

  function listen() {
    if (!call || !call.id || recognition) return;
    if (speaking && !duplex.checked) return;
    const mine = new Recognition();
    mine.lang = navigator.language || "en-GB";
    mine.interimResults = true;
    mine.continuous = false;
    let heard = "";
    let failed = false;
    mine.onresult = (e) => {
      failures = 0;
      heard = Array.from(e.results, (r) => r[0].transcript).join(" ");
      // Words, not noise: only now is Roylance cut off.
      if (!userSpeaking) takeFloor();
      else if (Date.now() - floorTakenAt > HEARING_REPEAT_MS) {
        floorTakenAt = Date.now();
        post({ type: "speech_start", text: null });
      }
      panel.caption("user", heard);
    };
    mine.onerror = (e) => {
      // "no-speech" and "aborted" are normal pauses. Network and microphone errors are retried.
      if (e.error === "no-speech" || e.error === "aborted") return;
      if (RETRIED_ERRORS.has(e.error) && ++failures < FAILURES_MAX) {
        failed = true;
        return;
      }
      hangUp(`Voice call ended: speech recognition failed (${e.error}).`, { error: true });
    };
    mine.onend = () => {
      const current = recognition === mine;
      if (current) recognition = null;
      if (!call) return;
      if (userSpeaking && (current || heard.trim())) {
        userSpeaking = false;
        if (heard.trim()) post({ type: "utterance", text: heard.trim() });
        else post({ type: "speech_abandoned" });
        render();
      }
      if (current && failed) listenTimer = setTimeout(listen, RETRY_MS);
      else if (current) listen();
    };
    recognition = mine;
    mine.start();
    render();
  }

  // --- The call ---

  function handle(type, data, sessionId) {
    if (type === "call") {
      call.id = data.call_id;
      listen();
    } else if (type === "say") {
      say(data);
    } else if (type === "trace") {
      panel.trace(data);
    } else if (type === "latency") {
      panel.latency(data.seconds);
    } else if (type === "ended") {
      if (call) addNotice(data.reason);
    } else if (state.activeSessionId === sessionId) {
      // The chat's turn is drawn only in its own chat.
      drawTurnEvent(type, data, sessionId);
    }
    render();
  }

  // Forked turns stream together. When the events switch turn, the open bubble closes.
  function drawTurnEvent(type, data, sessionId) {
    if (data.turn !== drawnTurn) {
      endTurn();
      drawnTurn = data.turn;
    }
    if (type === "user_message") {
      addUserBubble(data.text);
      showPending();
    } else if (type === "done") {
      endTurn();
      drawnTurn = null;
      showUsage(data.usage);
      loadSessions().catch(() => {});
      if (data.question_pending) watchForQuestion(sessionId);
      // A reply just ended: a check-in may be due.
      document.dispatchEvent(new CustomEvent("mop:turn-end", { detail: sessionId }));
    } else {
      handleTurnEvent(type, data);
      if (type === "error") endTurn();
    }
  }

  async function start() {
    // An open check-in holds the chat until it is acknowledged.
    if (isCheckinOpen() || starting) return;
    starting = true;
    try {
      if (!state.activeSessionId) await createSession();
      await historyLoaded();
    } finally {
      starting = false;
    }
    const sessionId = state.activeSessionId;
    const mine = { id: null, sessionId, abort: new AbortController() };
    call = mine;
    panel.show();
    render();
    let reason = "The call's stream ended.";
    try {
      const resp = await fetch(`/api/sessions/${sessionId}/voice`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ web_search: state.web.search, web_fetch: state.web.fetch }),
        signal: mine.abort.signal,
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      for await (const { type, data } of sseEvents(resp.body)) {
        if (call !== mine) break;
        handle(type, data, sessionId);
        if (type === "ended") break;
      }
    } catch (err) {
      if (err.name !== "AbortError") {
        reason = `Voice call error: ${err.message}`;
        addNotice(reason, { error: true });
      }
    } finally {
      if (call === mine) hangUp(reason);
    }
  }

  // `reason` goes to the server log. An error is also shown in the chat.
  function hangUp(reason, { error = false } = {}) {
    if (!call) return;
    const ended = call;
    call = null;
    post({ type: "hangup", text: reason }, ended);
    // The stream is closed after the hang-up is sent.
    sending.then(() => ended.abort.abort());
    clearTimeout(listenTimer);
    failures = 0;
    stopListening();
    cutSpeech();
    userSpeaking = false;
    panel.hide();
    if (state.activeSessionId === ended.sessionId) endTurn();
    clearTimeout(checkinTimer);
    if (error) addNotice(reason, { error: true });
    render();
  }

  button.addEventListener("click", () => {
    if (call) return hangUp("The user pressed the end call button.");
    // iOS Safari speaks only after the page has spoken inside a tap. Speech arrives later.
    speechSynthesis.speak(new SpeechSynthesisUtterance(""));
    start();
  });
  document.getElementById("voice-interrupt").addEventListener("click", () => {
    if (!speaking) return;
    takeFloor();
    listen();
  });
  document.addEventListener("keydown", (e) => {
    if (!call) return;
    if (e.key === "Escape") hangUp("The user pressed Escape.");
    const typing =
      e.target instanceof HTMLElement &&
      e.target.closest("input:not([type=checkbox]), textarea, [contenteditable]");
    if (e.key === " " && !typing) {
      // Space belongs to the call. It must not press a focused button and hang up.
      e.preventDefault();
      if (!speaking) return;
      takeFloor();
      listen();
    }
  });
  document.addEventListener("mop:checkin-open", () => {
    if (!call) return;
    clearTimeout(checkinTimer);
    checkinTimer = setTimeout(
      () =>
        hangUp("Voice call ended: the check-in was not answered in 2 minutes.", { error: true }),
      CHECKIN_ANSWER_MS,
    );
  });
  document.addEventListener("mop:checkin-close", () => clearTimeout(checkinTimer));
  // A focused button is pressed on keyup. The call keeps Space for itself.
  document.addEventListener("keyup", (e) => {
    if (call && e.key === " " && e.target instanceof HTMLButtonElement) e.preventDefault();
  });
  // The call belongs to one chat. Leaving the chat ends it.
  document.addEventListener("mop:active-session", () => {
    if (call && state.activeSessionId !== call.sessionId) hangUp("The user left the chat.");
  });
  render();
}
