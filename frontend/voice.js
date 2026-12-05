// Live voice call. See specs/voice/spec.md.
// The server runs the call: a fast voice agent (Roylance) with text agents behind it.
// This page is its ears and mouth. Speech in: the microphone, streamed to the server, which
// hears the user (specs/voice/speech-recognition.md). Speech out: audio made on the server,
// played as it arrives on the same socket (specs/voice/speech-output.md).
// What the server heard, and the chat's turn, arrive on the call's event stream.

import { showUsage } from "./ally.js";
import { LOGGED_OUT, loggedOut, request } from "./api.js";
import { isCheckinOpen } from "./checkins.js";
import { watchForQuestion } from "./questions.js";
import { createSession, historyLoaded, loadSessions } from "./sessions.js";
import { state } from "./state.js";
import { handleTurnEvent, sseEvents } from "./stream.js";
import { addNotice, addUserBubble, endTurn, showPending } from "./transcript.js";

const canCall =
  typeof window !== "undefined" &&
  Boolean(navigator.mediaDevices && navigator.mediaDevices.getUserMedia) &&
  "AudioWorkletNode" in window;

// Without headphones, the microphone is muted while Roylance speaks, and this long after.
const LISTEN_DELAY_MS = 250;
// The first audio of a snippet starts this far ahead, so the next chunk is in time.
const PLAY_LEAD_S = 0.05;
// Space takes the floor. If the server hears no speech in this long, Roylance may go on.
const FLOOR_WAIT_MS = 5000;
const LOG_LIMIT = 300;
const DUPLEX_KEY = "mop-voice-duplex";
// A check-in that opens during a call ends the call if it is not answered in time.
const CHECKIN_ANSWER_MS = 120_000;
const AUDIO_CLOSED = "Voice call ended: the microphone's audio stream closed.";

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
  // The snippet being played: { snippet, text, rate, context, sources, ended, startAt,
  // next, samples, done }. Its audio arrives in pieces; `done` when the last has come.
  let speaking = null;
  // speech_start was sent, and the server has not yet sent back what it heard.
  let userSpeaking = false;
  // Utterances the server heard start and has not yet transcribed. They can overlap.
  let hearing = 0;
  // Microphone frames are not sent before this time (headphones off, Roylance just spoke).
  let mutedUntil = 0;
  let floorTimer = null;
  // The chat turn whose events were drawn last.
  let drawnTurn = null;
  let checkinTimer = null;
  let starting = false;
  // Input is posted one request at a time, so it arrives in order.
  let sending = Promise.resolve();

  function post(body, to = call) {
    if (!to || !to.id) return;
    sending = sending
      .then(() =>
        request(`/api/voice/${to.id}/input`, {
          method: "POST",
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

  // Stop the speech. Returns the part of the text the user heard, by the playback time.
  function cutSpeech() {
    if (!speaking) return null;
    const cut = speaking;
    speaking = null;
    for (const source of cut.sources) {
      source.onended = null;
      source.stop();
    }
    if (cut.startAt === null || !cut.samples) return "";
    const played = cut.context.currentTime - cut.startAt;
    const share = Math.min(Math.max(played / (cut.samples / cut.rate), 0), 1);
    const heard = cut.text.slice(0, Math.round(cut.text.length * share));
    // Whole words only.
    return share >= 1 ? cut.text : heard.slice(0, Math.max(heard.lastIndexOf(" "), 0)).trim();
  }

  // The server announces a snippet. Its audio follows on the socket.
  function say(mine, { snippet, text, rate, error }) {
    // The user started to talk as this was sent. The server drops it too.
    if (userSpeaking) return;
    cutSpeech();
    if (!rate) {
      // The speech failed. The words are shown instead, and the server does not wait.
      panel.trace({
        t: (performance.now() - mine.began) / 1000,
        actor: "Speech",
        kind: "error",
        text: `${snippet}: ${error}`,
      });
      panel.caption("roylance", text);
      return;
    }
    const context = mine.mic.context;
    if (context.state === "suspended") context.resume();
    speaking = {
      snippet,
      text,
      rate,
      context,
      sources: [],
      ended: 0,
      startAt: null,
      next: 0,
      samples: 0,
      done: false,
    };
    panel.caption("roylance", text);
    render();
  }

  // A piece of the current snippet's audio, or its end (no samples).
  function play(snippet, pcm) {
    const s = speaking;
    if (!s || s.snippet !== snippet) return;
    if (pcm.byteLength === 0) {
      s.done = true;
      finishIfPlayed(s);
      return;
    }
    const ints = new Int16Array(pcm);
    const buffer = s.context.createBuffer(1, ints.length, s.rate);
    const floats = buffer.getChannelData(0);
    for (let i = 0; i < ints.length; i++) floats[i] = ints[i] / 32768;
    const source = s.context.createBufferSource();
    source.buffer = buffer;
    source.connect(s.context.destination);
    const at = Math.max(s.context.currentTime + (s.startAt === null ? PLAY_LEAD_S : 0), s.next);
    if (s.startAt === null) s.startAt = at;
    source.start(at);
    s.next = at + buffer.duration;
    s.samples += ints.length;
    s.sources.push(source);
    source.onended = () => {
      s.ended += 1;
      finishIfPlayed(s);
    };
  }

  function finishIfPlayed(s) {
    if (speaking !== s || !s.done || s.ended < s.sources.length) return;
    speaking = null;
    post({ type: "spoken", snippet: s.snippet });
    mutedUntil = Date.now() + LISTEN_DELAY_MS;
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
    const mic = { context, stream: null, socket: null, node: null, closed: false };
    mic.ready = navigator.mediaDevices
      .getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      })
      .then(async (stream) => {
        mic.stream = stream;
        // The call ended while the permission prompt was open.
        if (mic.closed) {
          for (const track of stream.getTracks()) track.stop();
          return;
        }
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
    socket.onmessage = (e) => {
      if (call !== mine) return;
      if (typeof e.data === "string") {
        const message = JSON.parse(e.data);
        if (message.type === "say") say(mine, message);
        return;
      }
      // A snippet id's length, the id, then 16-bit PCM.
      const bytes = new Uint8Array(e.data);
      const snippet = new TextDecoder().decode(bytes.subarray(1, 1 + bytes[0]));
      play(snippet, e.data.slice(1 + bytes[0]));
    };
    mic.node.port.onmessage = (e) => {
      if (socket.readyState !== WebSocket.OPEN) return;
      // Without headphones the microphone would hear Roylance.
      if (!duplex.checked && (speaking || Date.now() < mutedUntil)) return;
      socket.send(e.data);
    };
  }

  // Stop the microphone and the audio at once. The socket closes when `after` settles,
  // so a hang-up posted before it reaches the server first.
  function closeMic(mic, after = Promise.resolve()) {
    if (!mic) return;
    mic.closed = true;
    if (mic.stream) for (const track of mic.stream.getTracks()) track.stop();
    mic.context.close().catch(() => {});
    const socket = mic.socket;
    if (!socket) return;
    socket.onclose = null;
    socket.onmessage = null;
    after.then(() => socket.close());
  }

  // --- The call ---

  function handle(type, data, sessionId) {
    if (type === "call") {
      call.id = data.call_id;
      streamMic(call);
    } else if (type === "hearing") {
      hearing += 1;
      // Speech came: the floor is the user's until the transcript.
      clearTimeout(floorTimer);
      if (!userSpeaking) takeFloor();
    } else if (type === "heard") {
      clearTimeout(floorTimer);
      hearing = Math.max(hearing - 1, 0);
      userSpeaking = hearing > 0;
      panel.caption("user", data.lost ? "(your words were lost)" : data.text || "…");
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
    } catch (err) {
      closeMic(mic);
      throw err;
    } finally {
      starting = false;
    }
    const sessionId = state.activeSessionId;
    const mine = {
      id: null,
      sessionId,
      abort: new AbortController(),
      mic,
      began: performance.now(),
    };
    call = mine;
    state.inCall = true;
    panel.show();
    render();
    let reason = "The call's stream ended.";
    try {
      await mic.ready;
      const resp = await request(`/api/sessions/${sessionId}/voice`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ web_search: state.web.search, web_fetch: state.web.fetch }),
        signal: mine.abort.signal,
      });
      if (loggedOut(resp)) throw new Error(LOGGED_OUT);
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
      } else if (err.message === LOGGED_OUT) {
        reason = LOGGED_OUT;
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
    state.inCall = false;
    post({ type: "hangup", text: reason }, ended);
    // The stream and the socket are closed after the hang-up is sent.
    sending.then(() => ended.abort.abort());
    clearTimeout(floorTimer);
    hearing = 0;
    cutSpeech();
    closeMic(ended.mic, sending);
    userSpeaking = false;
    panel.hide();
    if (state.activeSessionId === ended.sessionId) endTurn();
    clearTimeout(checkinTimer);
    if (error) addNotice(reason, { error: true });
    render();
  }

  button.addEventListener("click", () => {
    if (call) return hangUp("The user pressed the end call button.");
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
