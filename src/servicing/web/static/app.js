// Single-page UI: simulated login, text chat and voice. Every turn, typed or spoken, arrives as
// events on the chat WebSocket, so both render the same way (transcript, streamed reply, cards).
const $ = (id) => document.getElementById(id);

let ws = null;
let packs = new Map(); // workflow packs this customer can use: id -> { id, title, suggestions }
const dropped = []; // sentences the number check dropped this session
let botBubble = null;
const proposalCards = new Map(); // proposal id -> confirmation card element
let pc = null; // voice peer connection
let micStream = null;

function el(tag, attrs = {}, text) {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
  if (text !== undefined) node.textContent = text;
  return node;
}

function append(node) {
  $("log").appendChild(node);
  $("log").scrollTop = $("log").scrollHeight;
}

function renderCard(ev) {
  const card = el("div", { class: ev.card?.kind === "confirm" ? "card confirm" : "card" });
  if (ev.status !== "ok") {
    card.classList.add("unavailable");
    card.appendChild(el("p", {}, `Couldn't load ${ev.name.replaceAll("_", " ")}: ${ev.error ?? "unavailable"}`));
    return card;
  }
  if (!ev.card && !ev.notes.length) return null;
  if (ev.status === "degraded") card.classList.add("degraded");
  if (ev.card) card.appendChild(el("h3", {}, ev.card.title));
  if (!ev.card) {
    ev.notes.forEach((n) => card.appendChild(el("div", { class: "notes" }, `⚠ ${n}`)));
    return card;
  }
  const table = el("table", { class: ev.card.kind });
  if (ev.card.columns.length) {
    const head = el("tr");
    ev.card.columns.forEach((c) => head.appendChild(el("th", {}, c)));
    table.appendChild(head);
  }
  ev.card.rows.forEach((row) => {
    const tr = el("tr");
    row.forEach((cell) => tr.appendChild(el("td", {}, cell)));
    table.appendChild(tr);
  });
  card.appendChild(table);
  if (ev.proposal) {
    card.appendChild(el("div", { class: "approval" }));
    proposalCards.set(ev.proposal.id, card);
    showApproval(ev.proposal.id, { stage: "confirm" });
  }
  ev.notes.forEach((n) => card.appendChild(el("div", { class: "notes" }, `⚠ ${n}`)));
  if (ev.sources.length) {
    const src = el("div", { class: "sources" }, "Source — ");
    ev.sources.forEach((s, i) => {
      if (i) src.appendChild(document.createTextNode(" · "));
      const label = `${s.system}: ${s.record}${s.stale ? ` (cached copy from ${s.as_of})` : ""}`;
      src.appendChild(el("span", s.stale ? { class: "stale" } : {}, label));
    });
    card.appendChild(src);
  }
  return card;
}

// --- voice indicator: who has the floor, derived from the server's speech events ---

const VOICE_LABELS = {
  connecting: ["Connecting…", "Setting up the microphone and audio."],
  listening: ["Listening", "Go ahead, I'm listening."],
  hearing: ["Hearing you", "I'll answer when you pause."],
  thinking: ["Thinking", "Checking your account…"],
  speaking: ["Speaking", "Interrupt any time, just start talking."],
};
const floor = { user: false, bot: false, turn: false };
let voiceState = "off";
let meters = null; // { ctx, mic, bot, raf }

function setVoiceState(state, hint) {
  voiceState = state;
  const bar = $("voice-bar");
  bar.hidden = state === "off";
  bar.dataset.state = state;
  const [label, defaultHint] = VOICE_LABELS[state] ?? ["Voice unavailable", ""];
  $("voice-label").textContent = label;
  $("voice-hint").textContent = hint ?? defaultHint;
}

// Bot audio wins (it's what the user hears); then the user's own speech; then a running turn.
function updateFloor() {
  if (!pc || ["off", "connecting", "error"].includes(voiceState)) return;
  setVoiceState(floor.bot ? "speaking" : floor.user ? "hearing" : floor.turn ? "thinking" : "listening");
}

function onSpeech(kind) {
  if (kind === "user_speech_started") floor.user = true;
  else if (kind === "user_speech_stopped") floor.user = false;
  else if (kind === "bot_speech_started") floor.bot = true;
  else if (kind === "bot_speech_stopped") floor.bot = false;
  else return;
  updateFloor();
}

// Audio level meters: bar heights follow the mic while listening and the bot while speaking.
function analyserFor(stream) {
  const analyser = meters.ctx.createAnalyser();
  analyser.fftSize = 256;
  analyser.smoothingTimeConstant = 0.6;
  meters.ctx.createMediaStreamSource(stream).connect(analyser);
  return analyser;
}

function startMeters() {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return;
  meters = { ctx: new AudioCtx(), mic: null, bot: null, raf: 0 };
  meters.ctx.resume();
  const bars = [...$("voice-viz").children];
  const order = [3, 1, 0, 2, 4]; // lowest band in the middle bar
  const bins = new Uint8Array(128);
  const tick = () => {
    const source = voiceState === "speaking" ? meters.bot : ["listening", "hearing"].includes(voiceState) ? meters.mic : null;
    if (source) {
      source.getByteFrequencyData(bins);
      // Speech energy sits roughly in bins 1-22 (~190 Hz to 4 kHz at 48 kHz, fftSize 256): five bands.
      bars.forEach((bar, i) => {
        const band = order[i];
        let sum = 0;
        for (let b = 1 + band * 4; b < 5 + band * 4; b++) sum += bins[b];
        const level = Math.min(1, (sum / 4 / 255) * 1.6);
        bar.style.setProperty("--lvl", (0.15 + 0.85 * level).toFixed(2));
      });
    } else {
      bars.forEach((bar) => bar.style.removeProperty("--lvl"));
    }
    meters.raf = requestAnimationFrame(tick);
  };
  tick();
}

function stopMeters() {
  if (!meters) return;
  cancelAnimationFrame(meters.raf);
  meters.ctx.close();
  meters = null;
  [...$("voice-viz").children].forEach((bar) => bar.style.removeProperty("--lvl"));
}

// --- confirmation cards (ADR-0008): approval happens here or by saying yes/no; code decides ---

function sendAction(proposalId, decision, otp) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ type: "action", proposal_id: proposalId, decision, otp }));
}

function button(label, cls, onclick) {
  const b = el("button", { type: "button", class: cls }, label);
  b.onclick = onclick;
  return b;
}

const FINAL_STAGES = { done: "ok", failed: "bad", unknown: "warn", cancelled: "muted", expired: "muted", otp_failed: "bad", stale: "muted" };

function showApproval(id, update) {
  const card = proposalCards.get(id);
  if (!card) return;
  const box = card.querySelector(".approval");
  box.replaceChildren();
  if (update.stage === "confirm") {
    box.append(
      button("Confirm", "primary", () => sendAction(id, "confirm")),
      button("Cancel", "secondary", () => sendAction(id, "cancel")),
      el("span", { class: "hint" }, "or say yes or no"),
    );
  } else if (update.stage === "otp") {
    const form = el("form", { class: "otp" });
    const input = el("input", {
      inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", pattern: "[0-9]{6}",
      placeholder: "6-digit code", "aria-label": "One-time code",
    });
    form.append(input, button("Verify", "primary", () => {}), button("Cancel", "secondary", () => sendAction(id, "cancel")));
    form.querySelector(".primary").type = "submit";
    form.onsubmit = (e) => {
      e.preventDefault();
      sendAction(id, "otp", input.value.trim());
      input.value = "";
    };
    box.appendChild(form);
    const hint = `Code sent to mobile ending ${update.otp_to ?? ""} (demo: shown in the Dev panel)`;
    box.appendChild(el("div", { class: update.error ? "hint bad" : "hint" }, update.error ?? hint));
    input.focus();
  } else if (update.stage === "submitting") {
    box.appendChild(el("div", { class: "status" }, "Submitting…"));
  } else if (update.stage in FINAL_STAGES) {
    const text = update.stage === "stale" ? "No longer pending." : update.message ?? update.stage;
    box.appendChild(el("div", { class: `status ${FINAL_STAGES[update.stage]}` }, text));
    proposalCards.delete(id);
  }
}

function onEvent(ev) {
  switch (ev.type) {
    case "turn_start": {
      floor.turn = true;
      updateFloor();
      botBubble = null;
      const bubble = el("div", { class: ev.channel === "ui" ? "msg user ui" : "msg user" });
      if (ev.channel === "voice") bubble.appendChild(el("span", { class: "channel" }, "🎙"));
      bubble.appendChild(document.createTextNode(ev.user_text));
      append(bubble);
      break;
    }
    case "text":
      if (!botBubble) {
        botBubble = el("div", { class: "msg bot" }, "");
        append(botBubble);
      }
      botBubble.textContent += ev.text;
      $("log").scrollTop = $("log").scrollHeight;
      break;
    case "tool_finished": {
      const card = renderCard(ev);
      if (card) append(card);
      botBubble = null; // text after a card starts a new bubble
      break;
    }
    case "turn_end":
      floor.turn = false;
      updateFloor();
      if (ev.interrupted && botBubble) botBubble.textContent += " …";
      {
        const meta = el("div", { class: "meta" }, ev.interrupted ? `interrupted after ${ev.ms} ms` : `${ev.ms} ms`);
        if (ev.trace_id) {
          const link = el("button", { type: "button", class: "link small-link", title: `trace ${ev.trace_id}` }, "timeline");
          link.onclick = () => showTimeline(ev.trace_id, true);
          meta.append(" · ", link);
          if (!$("dev").hidden) showTimeline(ev.trace_id, false);
        }
        append(meta);
      }
      $("send").disabled = false;
      break;
    case "voice_state":
      // "disconnected" needs no handling: the peer connection's own state change already stops voice,
      // and a late one from an old session mustn't stop a new one.
      if (ev.state === "connected" && pc) {
        setVoiceState("listening");
        updateFloor();
      }
      break;
    case "action_update":
      showApproval(ev.proposal_id, ev);
      break;
    case "pack_switched":
      setPack(ev.pack_id, true);
      break;
    case "grounding_violation":
      dropped.push(ev);
      console.warn("number check dropped a sentence", ev.figures, ev.sentence);
      break;
    case "voice_speech":
      onSpeech(ev.kind);
      break;
    case "voice_latency":
      console.debug("voice latency", ev.lines);
      break;
    case "voice_echo_suppressed":
      console.debug("echo suppressed", ev.text, ev.score);
      break;
    case "error":
      append(el("div", { class: "msg error" }, ev.message));
      break;
  }
}

function connect() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/chat`);
  ws.onmessage = (m) => onEvent(JSON.parse(m.data));
  ws.onclose = (e) => {
    if (e.code === 4401) return showLogin();
    if (!$("chat").hidden) append(el("div", { class: "msg error" }, "Connection closed. Reload to reconnect."));
  };
}

function send(text) {
  if (!text.trim() || !ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ text }));
  $("send").disabled = true;
}

// --- voice: plain browser WebRTC against the server's SmallWebRTC endpoint ---

function iceGatheringComplete(peer) {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  return new Promise((resolve) => {
    const check = () => {
      if (peer.iceGatheringState === "complete") {
        peer.removeEventListener("icegatheringstatechange", check);
        resolve();
      }
    };
    peer.addEventListener("icegatheringstatechange", check);
    setTimeout(resolve, 2000); // localhost host candidates arrive almost at once; don't hang
  });
}

async function startVoice() {
  Object.assign(floor, { user: false, bot: false, turn: false });
  setVoiceState("connecting");
  startMeters(); // inside the click, so the browser lets the audio context start
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    pc = new RTCPeerConnection();
    // The server expects audio on the first transceiver.
    micStream.getAudioTracks().forEach((track) => pc.addTrack(track, micStream));
    if (meters) meters.mic = analyserFor(micStream);
    pc.ontrack = (e) => {
      const stream = e.streams[0] ?? new MediaStream([e.track]);
      $("bot-audio").srcObject = stream;
      if (meters) meters.bot = analyserFor(stream);
    };
    pc.onconnectionstatechange = () => {
      if (["failed", "closed", "disconnected"].includes(pc?.connectionState)) stopVoice();
    };
    await pc.setLocalDescription(await pc.createOffer());
    await iceGatheringComplete(pc);
    const r = await fetch("/api/voice/offer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sdp: pc.localDescription.sdp, type: pc.localDescription.type }),
    });
    if (!r.ok) throw new Error((await r.json()).detail ?? `HTTP ${r.status}`);
    await pc.setRemoteDescription(await r.json());
    $("mic").classList.add("live");
    $("mic").setAttribute("aria-label", "Stop voice");
    $("mic").title = "Stop voice";
  } catch (err) {
    stopVoice();
    setVoiceState("error", err.message);
  }
}

function stopVoice() {
  if (pc) pc.close();
  pc = null;
  if (micStream) micStream.getTracks().forEach((t) => t.stop());
  micStream = null;
  $("bot-audio").srcObject = null;
  $("mic").classList.remove("live");
  $("mic").setAttribute("aria-label", "Start voice");
  $("mic").title = "Talk";
  stopMeters();
  setVoiceState("off");
}

// --- dev panel: fault injection and live backend state (local demo only) ---

const PROFILES = ["normal", "slow", "flaky", "down"];
let devTimer = null;
const systemRows = new Map();

function systemRow(system) {
  if (systemRows.has(system)) return systemRows.get(system);
  const select = el("select", { "aria-label": `${system} fault` });
  PROFILES.forEach((p) => select.appendChild(el("option", { value: p }, p)));
  select.onchange = async () => {
    const r = await fetch(`/api/dev/faults/${system}`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile: select.value }),
    });
    if (!r.ok) console.error(`fault update for ${system} failed: ${r.status}`);
    select.blur();
    refreshDev();
  };
  const pill = el("span");
  const tr = el("tr");
  const pickCell = el("td");
  pickCell.appendChild(select);
  const pillCell = el("td");
  pillCell.appendChild(pill);
  tr.append(el("td", {}, system), pickCell, pillCell);
  $("dev-systems").appendChild(tr);
  const row = { select, pill };
  systemRows.set(system, row);
  return row;
}

async function refreshDev() {
  const r = await fetch("/api/dev/state");
  if (!r.ok) return;
  const state = await r.json();
  Object.entries(state.faults).forEach(([system, profile]) => {
    const row = systemRow(system);
    // Rows are updated in place, never rebuilt: the panel refreshes every second, and
    // replacing an open <select> closes it and drops the user's pick.
    if (document.activeElement !== row.select) row.select.value = profile;
    const breaker = state.breakers[system] ?? "closed";
    row.pill.className = `pill ${breaker}`;
    row.pill.textContent = `breaker ${breaker.replace("_", "-")}`;
  });
  $("dev-grounding").replaceChildren(
    ...(dropped.length
      ? dropped.slice(-5).map((d) => el("div", { class: "sms" }, `${d.sentence} — not from a tool: ${d.figures.join(", ")}`))
      : [el("div", { class: "muted small" }, "Nothing dropped this session.")]),
  );
  $("dev-sms").replaceChildren(
    state.stub_sms
      ? el("div", { class: "sms" }, `To mobile ending ${state.stub_sms.to}: your code for "${state.stub_sms.action}" is ${state.stub_sms.code}`)
      : el("div", { class: "muted small" }, "No code waiting."),
  );
  const audit = $("dev-audit");
  audit.replaceChildren();
  state.audit.forEach((r) => {
    const tr = el("tr");
    tr.appendChild(el("td", {}, r.at.slice(11, 19)));
    tr.appendChild(el("td", {}, r.action.replace("_", " ")));
    tr.appendChild(el("td", r.outcome === "done" ? {} : { class: "bad" }, r.outcome + (r.reconciled ? " (reconciled)" : "")));
    tr.appendChild(el("td", {}, [r.request_id, r.confirmed_via, r.otp && r.otp !== "not_required" ? `otp ${r.otp}` : null].filter(Boolean).join(" · ")));
    audit.appendChild(tr);
  });
  const calls = $("dev-calls");
  calls.replaceChildren();
  state.calls.forEach((c) => {
    const tr = el("tr");
    tr.appendChild(el("td", {}, c.at.slice(11, 23)));
    tr.appendChild(el("td", {}, `${c.system}${c.attempt > 1 ? ` #${c.attempt}` : ""}`));
    tr.appendChild(el("td", c.outcome === "ok" ? {} : { class: "bad" }, c.outcome));
    tr.appendChild(el("td", {}, `${c.ms} ms`));
    calls.appendChild(tr);
  });
}

// --- turn timeline: one turn's trace as a waterfall (ADR-0010) ---

function spanLabel(s) {
  const a = s.attrs;
  if (s.name === "turn") return `turn (${a["turn.channel"]}, ${a["turn.pack"]})`;
  if (s.name === "llm") {
    const ttft = a["llm.ttft_ms"] !== undefined ? `, first token ${a["llm.ttft_ms"]} ms` : "";
    return `model round ${a["llm.round"]}${ttft}`;
  }
  if (s.name === "tool") return `tool ${a["tool.name"]}${a["tool.status"] !== "ok" ? ` (${a["tool.status"]})` : ""}`;
  if (s.name === "backend") {
    const retry = a["backend.attempt"] > 1 ? ` #${a["backend.attempt"]}` : "";
    return `${a["backend.system"]} ${a["backend.op"]}${retry} ${a["backend.outcome"]}`;
  }
  if (s.name === "action") return `action ${a["action.name"]}: ${a["action.outcome"]}`;
  return s.name;
}

async function showTimeline(traceId, openPanel) {
  if (openPanel && $("dev").hidden) toggleDev();
  const r = await fetch(`/api/dev/trace/${traceId}`);
  if (!r.ok) return;
  const { spans } = await r.json();
  const byId = new Map(spans.map((s) => [s.id, s]));
  const depth = (s) => (s.parent && byId.has(s.parent) ? 1 + depth(byId.get(s.parent)) : 0);
  const total = Math.max(...spans.map((s) => s.start_ms + s.ms), 1);
  const turn = spans.find((s) => s.name === "turn");
  const rows = spans.map((s) => {
    const row = el("div", { class: `tl-row tl-${s.name}` });
    const label = el("div", { class: "tl-label", title: spanLabel(s) }, spanLabel(s));
    label.style.paddingLeft = `${depth(s) * 10}px`;
    const track = el("div", { class: "tl-track" });
    const bar = el("div", { class: "tl-bar" });
    bar.style.left = `${(s.start_ms / total) * 100}%`;
    bar.style.width = `max(2px, ${(s.ms / total) * 100}%)`;
    track.appendChild(bar);
    row.append(label, track, el("div", { class: "tl-ms" }, `${s.ms} ms`));
    return row;
  });
  const first = turn?.attrs["turn.first_text_ms"];
  const head = el("div", { class: "muted small" },
    `trace ${traceId.slice(0, 12)}… · ${total.toFixed(0)} ms${first !== undefined ? ` · first sentence at ${first} ms` : ""}`);
  $("dev-timeline").replaceChildren(head, ...rows);
}

function toggleDev() {
  const open = $("dev").hidden;
  $("dev").hidden = !open;
  clearInterval(devTimer);
  if (open) {
    refreshDev();
    devTimer = setInterval(refreshDev, 1000);
  }
}

// --- screens ---

function showLogin() {
  stopVoice();
  $("login").hidden = false;
  $("chat").hidden = true;
  $("who").hidden = true;
  $("logout").hidden = true;
}

// --- workflow packs: one per product; switching keeps the conversation (ADR-0007) ---

function setPack(id, announce) {
  const pack = packs.get(id);
  if (!pack) return;
  $("packs").querySelectorAll("button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.pack === id)));
  $("suggestions").replaceChildren(
    ...pack.suggestions.map((s) => {
      const b = el("button", { type: "button" }, s);
      b.onclick = () => send(s);
      return b;
    }),
  );
  $("input").placeholder = `Ask about your ${pack.title.toLowerCase()}…`;
  if (announce) append(el("div", { class: "divider" }, `Now helping with your ${pack.title.toLowerCase()}`));
}

async function switchPack(id) {
  const r = await fetch("/api/pack", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pack_id: id }),
  });
  if (!r.ok) append(el("div", { class: "msg error" }, "Couldn't switch product. Please try again."));
  // On success the server's pack_switched event updates every open view of this session.
}

function showChat(login) {
  $("login").hidden = true;
  $("chat").hidden = false;
  $("who").textContent = login.name;
  $("who").hidden = false;
  $("logout").hidden = false;
  $("log").replaceChildren();
  proposalCards.clear();
  dropped.length = 0;
  packs = new Map(login.packs.map((p) => [p.id, p]));
  $("packs").replaceChildren(
    ...login.packs.map((p) => {
      const b = el("button", { type: "button", role: "tab", "data-pack": p.id }, p.title);
      b.onclick = () => b.getAttribute("aria-selected") !== "true" && switchPack(p.id);
      return b;
    }),
  );
  $("packs").hidden = login.packs.length < 2;
  setPack(login.pack.id, false);
  $("input").focus();
  connect();
}

async function init() {
  const cfg = await (await fetch("/api/config")).json();
  if (cfg.llm === "scripted-mock") {
    $("mode").textContent = "Scripted mode: keyword-routed replies, real tools and figures";
    $("mode").hidden = false;
  }
  if (cfg.voice) $("mic").hidden = false;
  if (cfg.dev_panel) $("dev-toggle").hidden = false;
  cfg.customers.forEach((c) => {
    const b = el("button", {}, `${c.name} (${c.id})`);
    b.onclick = async () => {
      const r = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ customer_id: c.id }),
      });
      if (r.ok) showChat(await r.json());
    };
    $("customers").appendChild(b);
  });
  $("composer").onsubmit = (e) => {
    e.preventDefault();
    send($("input").value);
    $("input").value = "";
  };
  $("mic").onclick = () => (pc ? stopVoice() : startVoice());
  $("dev-toggle").onclick = toggleDev;
  $("dev-reset").onclick = async () => {
    await fetch("/api/dev/faults/reset", { method: "POST" });
    refreshDev();
  };
  $("logout").onclick = async () => {
    await fetch("/api/logout", { method: "POST" });
    if (ws) ws.close();
    showLogin();
  };
}

init();
