// Single-page UI: simulated login, text chat and voice. Every turn, typed or spoken, arrives as
// events on the chat WebSocket, so both render the same way (transcript, streamed reply, cards).
const $ = (id) => document.getElementById(id);
const SUGGESTIONS = [
  "My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?",
  "What about reducing the EMI instead?",
  "When is my next EMI due?",
];

let ws = null;
let botBubble = null;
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
  const card = el("div", { class: "card" });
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

function setVoiceStatus(text) {
  $("voice-status").textContent = text;
  $("voice-status").hidden = !text;
}

function onEvent(ev) {
  switch (ev.type) {
    case "turn_start": {
      botBubble = null;
      const bubble = el("div", { class: "msg user" });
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
      if (ev.interrupted && botBubble) botBubble.textContent += " …";
      append(el("div", { class: "meta" }, ev.interrupted ? `interrupted after ${ev.ms} ms` : `${ev.ms} ms`));
      $("send").disabled = false;
      break;
    case "voice_state":
      setVoiceStatus(ev.state === "connected" ? "Voice on — speak any time, interrupt whenever you like." : "");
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
  setVoiceStatus("Connecting voice…");
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    pc = new RTCPeerConnection();
    // The server expects audio on the first transceiver.
    micStream.getAudioTracks().forEach((track) => pc.addTrack(track, micStream));
    pc.ontrack = (e) => {
      $("bot-audio").srcObject = e.streams[0] ?? new MediaStream([e.track]);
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
  } catch (err) {
    stopVoice();
    setVoiceStatus(`Voice unavailable: ${err.message}`);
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
  setVoiceStatus("");
}

// --- dev panel: fault injection and live backend state (local demo only) ---

const PROFILES = ["normal", "slow", "flaky", "down"];
let devTimer = null;

async function refreshDev() {
  const r = await fetch("/api/dev/state");
  if (!r.ok) return;
  const state = await r.json();
  const systems = $("dev-systems");
  systems.replaceChildren();
  Object.entries(state.faults).forEach(([system, profile]) => {
    const tr = el("tr");
    tr.appendChild(el("td", {}, system));
    const select = el("select", { "aria-label": `${system} fault` });
    PROFILES.forEach((p) => {
      const opt = el("option", { value: p }, p);
      if (p === profile) opt.selected = true;
      select.appendChild(opt);
    });
    select.onchange = async () => {
      await fetch(`/api/dev/faults/${system}`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ profile: select.value }),
      });
      refreshDev();
    };
    const pickCell = el("td");
    pickCell.appendChild(select);
    tr.appendChild(pickCell);
    const breaker = state.breakers[system] ?? "closed";
    const pillCell = el("td");
    pillCell.appendChild(el("span", { class: `pill ${breaker}` }, `breaker ${breaker.replace("_", "-")}`));
    tr.appendChild(pillCell);
    systems.appendChild(tr);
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

function showChat(name) {
  $("login").hidden = true;
  $("chat").hidden = false;
  $("who").textContent = name;
  $("who").hidden = false;
  $("logout").hidden = false;
  $("log").replaceChildren();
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
      if (r.ok) showChat(c.name);
    };
    $("customers").appendChild(b);
  });
  SUGGESTIONS.forEach((s) => {
    const b = el("button", { type: "button" }, s);
    b.onclick = () => send(s);
    $("suggestions").appendChild(b);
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
