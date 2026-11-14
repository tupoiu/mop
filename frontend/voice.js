// Voice mode (prototype). See specs/voice/spec.md.
// Speech in: the browser's SpeechRecognition. Speech out: speechSynthesis.
// The spoken part is the quick answer: the first few sentences. The rest is on screen.

const Recognition =
  typeof window !== "undefined" && (window.SpeechRecognition || window.webkitSpeechRecognition);

const MAX_SPOKEN_SENTENCES = 3;

// --- Text to speak ---

// Markdown is for the eye. Speech gets the words only.
export function speakable(markdown) {
  return markdown
    .replace(/```[\s\S]*?(```|$)/g, " ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "")
    .replace(/[*_~|]/g, "")
    .replace(/[ \t]+/g, " ");
}

// Complete sentences at the start of `text`, and how much of it they use.
// A full stop counts only when white space follows: "3.5" and "example.com" stay whole.
export function leadingSentences(text) {
  const sentences = [];
  const boundary = /[.!?]+(?=\s)|\n+/g;
  let used = 0;
  for (let m = boundary.exec(text); m; m = boundary.exec(text)) {
    const sentence = text.slice(used, boundary.lastIndex).trim();
    if (sentence) sentences.push(sentence);
    used = boundary.lastIndex;
  }
  return { sentences, used };
}

// Feeds streamed reply text to speechSynthesis, sentence by sentence.
// `onIdle` runs once, when the reply has ended and the last sentence was spoken.
function createSpeaker(onIdle) {
  let raw = "";
  let handed = 0;
  let pending = 0;
  let ended = false;
  let cancelled = false;

  function settle() {
    if (ended && pending === 0 && !cancelled) onIdle();
  }

  function say(sentences) {
    for (const sentence of sentences.slice(handed, MAX_SPOKEN_SENTENCES)) {
      pending += 1;
      const utterance = new SpeechSynthesisUtterance(sentence);
      utterance.onend = utterance.onerror = () => {
        pending -= 1;
        settle();
      };
      speechSynthesis.speak(utterance);
    }
    handed = Math.max(handed, sentences.length);
  }

  return {
    push(fragment) {
      raw += fragment;
      say(leadingSentences(speakable(raw)).sentences);
    },
    end() {
      const text = speakable(raw);
      const { sentences, used } = leadingSentences(text);
      const tail = text.slice(used).trim();
      say(tail ? [...sentences, tail] : sentences);
      ended = true;
      settle();
    },
    cancel() {
      cancelled = true;
      speechSynthesis.cancel();
    },
  };
}

// --- Voice mode ---

// `submit` sends the composer's text as a normal message. It resolves to true if it sent.
export function watchVoice(submit) {
  const button = document.getElementById("voice-toggle");
  if (!button) return;
  if (!Recognition || !("speechSynthesis" in window)) {
    button.hidden = true;
    return;
  }
  const input = document.getElementById("composer-input");
  let on = false;
  let recognition = null;
  let speaker = null;

  function setState(state) {
    button.dataset.state = state;
    button.textContent = { off: "voice", listening: "listening…", busy: "voice on" }[state];
    button.setAttribute("aria-pressed", String(state !== "off"));
  }

  function listen() {
    if (!on) return;
    recognition = new Recognition();
    recognition.lang = navigator.language || "en-GB";
    recognition.interimResults = true;
    recognition.continuous = false;
    let heard = "";
    let final = false;
    recognition.onresult = (e) => {
      heard = Array.from(e.results, (r) => r[0].transcript).join(" ");
      final = e.results[e.results.length - 1].isFinal;
      input.value = heard;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    };
    recognition.onerror = (e) => {
      // "no-speech" and "aborted" are normal pauses. Anything else ends voice mode.
      if (e.error !== "no-speech" && e.error !== "aborted") leave();
    };
    recognition.onend = () => {
      recognition = null;
      if (!on) return;
      if (final && heard.trim()) {
        setState("busy");
        speaker = createSpeaker(listen);
        // Nothing was sent (a check-in holds the composer): no reply will come.
        Promise.resolve(submit()).then((sent) => {
          if (!sent) leave();
        });
      } else {
        listen();
      }
    };
    setState("listening");
    recognition.start();
  }

  function leave() {
    on = false;
    if (recognition) recognition.abort();
    if (speaker) speaker.cancel();
    speaker = null;
    setState("off");
  }

  button.addEventListener("click", () => {
    if (on) {
      leave();
    } else {
      on = true;
      listen();
    }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && on) leave();
  });
  document.addEventListener("mop:assistant-text", (e) => {
    if (on && speaker) speaker.push(e.detail);
  });
  document.addEventListener("mop:turn-end", () => {
    if (!on || !speaker) return;
    const done = speaker;
    speaker = null;
    done.end();
  });
  setState("off");
}
