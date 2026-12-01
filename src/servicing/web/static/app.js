// Single-page UI: simulated login, text chat over WebSocket, cards rendered from tool results.
const $ = (id) => document.getElementById(id);
const SUGGESTIONS = [
  "My EMI went up this month. Why? And if I prepay ₹50,000 today, how much interest would I save?",
  "What about reducing the EMI instead?",
  "When is my next EMI due?",
];

let ws = null;
let botBubble = null;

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
  if (!ev.card) return null;
  card.appendChild(el("h3", {}, ev.card.title));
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
  if (ev.sources.length) {
    const src = ev.sources.map((s) => `${s.system}: ${s.record}`).join(" · ");
    card.appendChild(el("div", { class: "sources" }, `Source — ${src}`));
  }
  return card;
}

function onEvent(ev) {
  switch (ev.type) {
    case "turn_start":
      botBubble = null;
      break;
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
      append(el("div", { class: "meta" }, `${ev.ms} ms`));
      $("composer").querySelector("button").disabled = false;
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
    append(el("div", { class: "msg error" }, "Connection closed. Reload to reconnect."));
  };
}

function send(text) {
  if (!text.trim() || !ws || ws.readyState !== WebSocket.OPEN) return;
  append(el("div", { class: "msg user" }, text));
  ws.send(JSON.stringify({ text }));
  $("composer").querySelector("button").disabled = true;
}

function showLogin() {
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
  cfg.customers.forEach((c) => {
    const b = el("button", {}, `${c.name} (${c.id})`);
    b.onclick = async () => {
      const r = await fetch("/api/login", {
        method: "POST", headers: { "Content-Type": "application/json" },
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
  $("logout").onclick = async () => {
    await fetch("/api/logout", { method: "POST" });
    if (ws) ws.close();
    showLogin();
  };
}

init();
