// Sample content for tests_e2e/test_visual_styles.py.
// The test evaluates this file as one function of the screen's options.
(s) => {
  const SESSIONS = `<li>Ethical HDMI cable purchasing</li>
<li class="active">Dual n-back sandbox audio</li>
<li>Authelia vs tinyauth</li>
<li>Sourdough hydration maths, second attempt at the 80% loaf</li>
<li>Voice latency study 4</li>
`;
  const CHAT = `<div class="bubble user">Why does the n-back block have no sound?</div>
<details class="tool-block"><summary>read_html_block</summary><pre>{"id": 41, "version": 3}</pre></details>
<div class="bubble assistant">
<p>The block runs in a sandboxed iframe without <code>allow-same-origin</code>, so the
<code>AudioContext</code> starts <strong>suspended</strong>. Two fixes:</p>
<ol><li>Resume it inside the first click handler.</li><li>Fall back to an <code>&lt;audio&gt;</code> element.</li></ol>
<pre><code>start.addEventListener("click", () =&gt; ctx.resume());</code><button class="copy-code">copy</button></pre>
<blockquote>Autoplay policy applies to every frame.</blockquote>
<table><thead><tr><th>Fix</th><th>Works offline</th></tr></thead>
<tbody><tr><td>resume()</td><td>yes</td></tr><tr><td>audio tag</td><td>yes</td></tr></tbody></table>
</div>
<div class="question-panel">
  <div class="question-head"><span class="question-label">Question</span>
  <button class="bar-button question-dismiss">×</button></div>
  <p class="question-text">Which state does a new AudioContext start in when no user gesture has happened?</p>
  <div class="question-body question-options">
    <button class="bar-button question-option">running</button>
    <button class="bar-button question-option chosen" disabled>suspended</button>
    <button class="bar-button question-option" disabled>closed</button>
  </div>
  <div class="question-result"><p class="question-verdict correct">✓</p>
  <p class="question-explanation">Autoplay policy keeps it suspended until a gesture.</p></div>
  <div class="question-actions"></div>
</div>
<div class="question-panel">
  <div class="question-head"><span class="question-label">Question</span></div>
  <p class="question-text">Name the iframe attribute that lists what a sandboxed frame may do.</p>
  <div class="question-body"><form class="question-form">
    <input class="question-input" type="text" value="allow">
    <button class="bar-button question-send">Answer</button></form></div>
  <div class="question-result"><p class="question-verdict wrong">Not quite.</p>
  <p class="question-error">Could not send the answer: 502</p></div>
  <div class="question-actions"><button class="bar-button">Discuss</button></div>
</div>
<div class="notice">Stopped.</div>
<div class="notice error">The model did not answer.</div>
`;
  const BLOCKS = `<div class="bubble user">Make me a dual 2-back I can play here.</div>
<div class="block-card">
  <header class="block-head"><span class="block-title">Dual 2-back</span><span class="block-version">v3</span>
  <span class="block-actions"><button class="bar-button" aria-pressed="true">load by default</button>
  <a class="bar-button" href="#">open</a></span></header>
  <div class="block-stage"><div class="block-idle">Press Load to run this block.</div></div>
</div>
<div class="block-request"><span>The block asks for microphone access.</span>
<button class="bar-button">Allow</button><button class="bar-button" disabled>Allowed for 1 hour</button></div>
<div class="bubble assistant search-hit"><p>Found it in the call log.</p></div>
<div class="bubble assistant pending">···</div>
`;
  const PALETTE = `<li role="option" aria-selected="true"><span class="palette-label"><span class="palette-chat">Dual n-back sandbox audio</span>
… the <span class="match-exact">AudioContext</span> starts suspended</span><span class="palette-meta">2h ago</span></li>
<li role="option"><span class="palette-label"><span class="palette-chat">Voice latency study 4</span>
… <span class="match-close">audio</span> chunks arrive late</span><span class="palette-meta">3d ago</span></li>
<li role="option" class="palette-empty"><span class="palette-label">No more matches</span></li>
`;
  const VOICE_AGENTS = `<li data-state="working">Chat2 · looking up</li><li>Chat3 · idle</li><li data-state="working">Chat · writing</li>
`;
  const VOICE_LOG = `<li data-kind="say">Roylance: It starts suspended until you click.</li>
<li>Chat2: lookup "autoplay policy chrome" 412 ms</li>
<li data-kind="error">Chat3: timed out after 8 s</li>
`;
  const ALLY = {
    "ally-topic": "sandboxed audio debugging",
    "ally-class": "Programming adjacent",
    "ally-time": "21:47",
    "ally-length": "1840/96W (A/U), 6M",
    "ally-model": "haiku-5.5",
    "model-line": "deepseek/deepseek-v4-flash · openrouter",
  };
  const conversations = { chat: CHAT, blocks: BLOCKS, empty: "" };
  s = {
    ...s,
    sessions: s.noActive ? SESSIONS.replace(' class="active"', "") : SESSIONS,
    conversation: conversations[s.conversation],
    text: { ...ALLY, ...s.text },
    palette: s.palette ? PALETTE : "",
    voiceAgents: VOICE_AGENTS,
    voiceLog: VOICE_LOG,
  };

  const $ = (id) => document.getElementById(id);
  $("session-list").innerHTML = s.sessions;
  $("conversation").innerHTML = s.conversation;
  for (const [id, text] of Object.entries(s.text)) $(id).textContent = text;
  if (s.warning) {
    $("ally-panel").classList.add("warning");
    $("ally-warning").hidden = false;
  }
  if (s.palette) {
    $("palette").hidden = false;
    $("palette-input").value = "//audio";
    $("palette-list").innerHTML = s.palette;
  }
  if (s.checkin) {
    $("checkin").hidden = false;
    $("checkin-question").textContent = "Are you in the right place?";
    $("composer-send").disabled = true;
  }
  if (s.voice) {
    const panel = $("voice-panel");
    panel.hidden = false;
    panel.dataset.state = s.voice;
    $("voice-state").textContent = s.voice;
    $("voice-latency").textContent = "first word 840 ms";
    $("voice-caption").textContent = "It starts suspended. Chrome waits for a click before it plays anything.";
    $("voice-agents").innerHTML = s.voiceAgents;
    $("voice-log-list").innerHTML = s.voiceLog;
    panel.querySelector(".voice-log").open = true;
    $("voice-toggle").setAttribute("aria-pressed", "true");
  }
  if (s.drawer) {
    $("sidebar").classList.add("open");
    $("sidebar-backdrop").hidden = false;
  }
  if (s.scrollEnd) $("conversation").scrollTop = $("conversation").scrollHeight;
  if (s.stop) {
    $("composer-send").classList.add("stop");
    $("composer-send").textContent = "Stop";
  }
}
