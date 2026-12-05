// Live voice call. See specs/voice/spec.md.
// The server runs the call: a fast voice agent (Roylance) with text agents behind it.
// This page is its ears and mouth. Speech in: the microphone, streamed to the server, which
// hears the user (specs/voice/speech-recognition.md). Speech out: speechSynthesis.
// What to say, and what the server heard, arrive on a stream.

import { showUsage } from "./ally.js";
import { isCheckinOpen } from "./checkins.js";
import { watchForQuestion } from "./questions.js";
import { createSession, historyLoaded, loadSessions } from "./sessions.js";
import { state } from "./state.js";
import { handleTurnEvent, sseEvents } from "./stream.js";
import { addNotice, addUserBubble, endTurn, showPending } from "./transcript.js";

const canCall =
  typeof window !== "undefined" &&
  Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia) &&
  "AudioWorkletNode" in window &&
  "speechSynthesis" in window;

// Without headphones, the microphone is muted while Roylance speaks, and this long after.
const LISTEN_DELAY_MS = 250;
// A voice that never reports the end of its speech is stopped after this long.
const SPEECH_BASE_MS = 4000;
const SPEECH_MS_PER_CHAR = 120;
// Default voices talk at about 150 words a minute. People talk at 170 to 210.
const SPEECH_RATE = 1.3;
// Space takes the floor. If the server hears no speech in this long, Roylance may go on.
const FLOOR_WAIT_MS = 5000;
const LOG_LIMIT = 300;
const DUPLEX_KEY = "mop-voice-duplex";
// A check-in that opens during a call ends the call if it is not answered in time.
const CHECKIN_ANSWER_MS = 120_000;
const AUDIO_CLOSED = "Voice call ended: the microphone's audio stream closed.";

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
  if (!canCall) {
    button.hidden = true;
    return;
  }
  const duplex = document.getElementById("voice-duplex");
  // On unless turned off: most calls are made with headphones.
  duplex.checked = stored(DUPLEX_KEY) !== "off";
  duplex.addEventListener("change", () => store(DUPLEX_KEY, duplex.checked ? "on" : "off"));
  const panel = createPanel();

  // The call that is on: { id, sessionId, abort, mic }. `id` arrives on the stream.
  let call = null;
  // The snippet being spoken: { snippet, text, chars, utterance }.
  let speaking = null;
  // speech_start was sent and the utterance has not been.
  let userSpeaking = false;
  // Microphone frames are not sent before this time (headphones off, Roylance just spoke).
  let mutedUntil = 0;
  let floorTimer = null;
  // The chat turn whose events were drawn last.
  let drawnTurn = null;
  let checkinTimer = null;
  let speechTimer = null;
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
      mutedUntil = Date.now() + LISTEN_DELAY_MS;
      render();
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

  // The user wants the floor: by key or button, or the server heard them start to speak.
  function takeFloor() {
    userSpeaking = true;
    clearTimeout(floorTimer);
    post({ type: "speech_start", text: cutSpeech() });
    render();
  }

  // Space or the button. If no speech follows, Roylance may carry on.
  function takeFloorByKey() {
    if (!speaking) return;
    takeFloor();
    floorTimer = setTimeout(() => {
      if (!userSpeaking) return;
      userSpeaking = false;
      post({ type: "speech_abandoned" });
      render();
    }, FLOOR_WAIT_MS);
  }

  // --- Speech in ---

  // Open the microphone and the audio context. Call inside the tap: iOS needs that.
  function openMic() {
    const context = new AudioContext();
    context.resume();
    const mic = { context, stream: null, socket: null, node: null };
    mic.ready = navigator.mediaDevices
      .getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      .then(async (stream) => {
        mic.stream = stream;
        await context.audioWorklet.addModule("/voice-capture.js");
        const node = new AudioWorkletNode(context, "voice-capture");
        // A node with no path to the output may not be run. Its output is silent.
        const sink = context.createGain();
        sink.gain.value = 0;
        context.createMediaStreamSource(stream).connect(node).connect(sink);
        sink.connect(context.destination);
        mic.node = node;
      });
    return mic;
  }

  // Stream the microphone to the call, once the call has an id.
  function streamMic(mine) {
    const mic = mine.mic;
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const socket = new WebSocket(`${scheme}://${location.host}/api/voice/${mine.id}/audio`);
    socket.binaryType = "arraybuffer";
    mic.socket = socket;
    socket.onclose = () => {
      if (call === mine) hangUp(AUDIO_CLOSED, { error: true });
    };
    mic.node.port.onmessage = (e) => {
      if (socket.readyState !== WebSocket.OPEN) return;
      // Without headphones the microphone would hear Roylance.
      if (!duplex.checked && (speaking || Date.now() < mutedUntil)) return;
      socket.send(e.data);
    };
  }

  function closeMic(mic) {
    if (!mic) return;
    if (mic.socket) {
      mic.socket.onclose = null;
      mic.socket.close();
    }
    if (mic.stream) for (const track of mic.stream.getTracks()) track.stop();
    mic.context.close().catch(() => {});
  }

  // --- The call ---

  function handle(type, data, sessionId) {
    if (type === "call") {
      call.id = data.call_id;
      streamMic(call);
    } else if (type === "hearing") {
      if (!userSpeaking) takeFloor();
    } else if (type === "heard") {
      clearTimeout(floorTimer);
      userSpeaking = false;
      panel.caption("user", data.lost ? "(your words were lost)" : data.text || "…");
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
    // The microphone and audio open inside the tap. iOS allows them only there.
    const mic = openMic();
    starting = true;
    try {
      if (!state.activeSessionId) await createSession();
      await historyLoaded();
    } finally {
      starting = false;
    }
    const sessionId = state.activeSessionId;
    const mine = { id: null, sessionId, abort: new AbortController(), mic };
    call = mine;
    panel.show();
    render();
    let reason = "The call's stream ended.";
    try {
      await mic.ready;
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
      if (err.name === "NotAllowedError") {
        reason = "Voice call ended: the microphone is not allowed.";
        addNotice(reason, { error: true });
      } else if (err.name !== "AbortError") {
        reason = `Voice call error: ${err.message}`;
        addNotice(reason, { error: true });
      }
    } finally {
      if (call === mine) hangUp(reason);
      else closeMic(mic);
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
    clearTimeout(floorTimer);
    closeMic(ended.mic);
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
  document.getElementById("voice-interrupt").addEventListener("click", takeFloorByKey);
  document.addEventListener("keydown", (e) => {
    if (!call) return;
    if (e.key === "Escape") hangUp("The user pressed Escape.");
    const typing =
      e.target instanceof HTMLElement &&
      e.target.closest("input:not([type=checkbox]), textarea, [contenteditable]");
    if (e.key === " " && !typing) {
      // Space belongs to the call. It must not press a focused button and hang up.
      e.preventDefault();
      takeFloorByKey();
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
