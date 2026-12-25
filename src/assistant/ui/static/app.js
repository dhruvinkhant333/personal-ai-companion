import { createPresence } from "/static/robot.js";

const TOKEN = document.querySelector('meta[name="companion-token"]')?.getAttribute("content") || "";
const STATE_LABELS = {
  IDLE: "Ready",
  LISTENING: "Listening...",
  THINKING: "Thinking...",
  SPEAKING: "Speaking...",
  EXECUTING: "Working...",
  WAITING_APPROVAL: "Approval needed",
};

const feed = document.getElementById("chat-feed");
const form = document.getElementById("chat-form");
const input = document.getElementById("chat-input");
const sendBtn = document.getElementById("send-btn");
const statePill = document.getElementById("state-pill");
const brandName = document.getElementById("brand-name");
const modelChip = document.getElementById("model-chip");
const kbChip = document.getElementById("kb-chip");
const remChip = document.getElementById("rem-chip");
const voiceStatus = document.getElementById("voice-status");
const voiceEngine = document.getElementById("voice-engine");
const voiceModel = document.getElementById("voice-model");
const stageInfo = document.getElementById("stage-info");
const pttBtn = document.getElementById("ptt-btn");
const newChatBtn = document.getElementById("new-chat-btn");
const reindexBtn = document.getElementById("reindex-btn");
const memAddToggle = document.getElementById("mem-add-toggle");
const memAddForm = document.getElementById("mem-add-form");
const memAddCat = document.getElementById("mem-add-cat");
const memAddInput = document.getElementById("mem-add-input");
const memRefresh = document.getElementById("mem-refresh");
const memoryList = document.getElementById("memory-list");
const stage = document.getElementById("presence-stage");
const canvas = document.getElementById("robot-canvas");
const portraitFrame = document.getElementById("portrait-frame");
const portraitImg = document.getElementById("portrait-img");
const modeToggle = document.getElementById("mode-toggle");
const confirmCard = document.getElementById("confirm-card");
const confirmTool = document.getElementById("confirm-tool");
const confirmPreview = document.getElementById("confirm-preview");
const confirmApprove = document.getElementById("confirm-approve");
const confirmDeny = document.getElementById("confirm-deny");

const presence = createPresence(stage, canvas);
let thinkMode = "auto";
let voiceLang = "en";
let isListening = false;
let currentState = "IDLE";
let inFlightCount = 0;
let activeConfirmId = null;
let lastVoiceTs = 0;
let pollTimer = null;
let appliedServerUi = false;
let activePresenceMode = "orb";
let lastPace = "1.0x";

function headers() {
  return { "Content-Type": "application/json", "X-Companion-Token": TOKEN };
}

function applyTheme(theme) {
  const clean = theme === "warm" ? "warm" : "midnight";
  document.documentElement.dataset.theme = clean;
  presence.setTheme(clean);
  document.querySelectorAll("[data-theme-btn]").forEach((b) => {
    b.classList.toggle("active", b.dataset.themeBtn === clean);
  });
  try { localStorage.setItem("companion_theme", clean); } catch (_e) {}
}

function applyPresence(mode) {
  const showPortrait = mode === "portrait" && !portraitFrame.classList.contains("no-avatar");
  activePresenceMode = showPortrait ? "portrait" : "orb";
  canvas.classList.toggle("hidden", showPortrait);
  portraitFrame.classList.toggle("hidden", !showPortrait);
  presence.setVisible(!showPortrait);
  stageInfo.textContent = `${activePresenceMode} · ${lastPace}`;
  document.querySelectorAll("[data-presence]").forEach((b) => {
    b.classList.toggle("active", b.dataset.presence === activePresenceMode);
  });
}

function setUIState(st) {
  const clean = st || "IDLE";
  currentState = clean;
  statePill.dataset.state = clean;
  statePill.textContent = STATE_LABELS[clean] || clean;
  stage.dataset.state = clean;
  presence.setState(clean);
}

function renderFormattedText(target, rawText) {
  target.textContent = "";
  const parts = String(rawText || "").split(/(```[\s\S]*?```)/g);
  for (const part of parts) {
    if (!part) continue;
    if (part.startsWith("```") && part.endsWith("```") && part.length >= 6) {
      const inner = part.slice(3, -3).replace(/^[a-zA-Z0-9_-]*\n/, "");
      const pre = document.createElement("pre");
      const code = document.createElement("code");
      code.textContent = inner;
      pre.appendChild(code);
      target.appendChild(pre);
    } else {
      const tokens = part.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/g);
      for (const tok of tokens) {
        if (!tok) continue;
        if (tok.startsWith("`") && tok.endsWith("`") && tok.length >= 2) {
          const c = document.createElement("code");
          c.textContent = tok.slice(1, -1);
          target.appendChild(c);
        } else if (tok.startsWith("**") && tok.endsWith("**") && tok.length >= 4) {
          const b = document.createElement("strong");
          b.textContent = tok.slice(2, -2);
          target.appendChild(b);
        } else {
          target.appendChild(document.createTextNode(tok));
        }
      }
    }
  }
}

function clearWelcome() {
  const w = feed.querySelector(".welcome-card");
  if (w) w.remove();
}

function addBubble(role, text = "") {
  clearWelcome();
  const wrap = document.createElement("div");
  wrap.className = `bubble ${role}`;
  const body = document.createElement("div");
  body.className = "bubble-body";
  renderFormattedText(body, text);
  wrap.appendChild(body);
  feed.appendChild(wrap);
  feed.scrollTop = feed.scrollHeight;
  return { wrap, body };
}

function attachKbChips(wrap, hits) {
  if (!hits || !hits.length) return;
  const details = document.createElement("details");
  details.className = "kb-details";
  const summary = document.createElement("summary");
  summary.textContent = `[KB] ${hits.length} source hit${hits.length === 1 ? "" : "s"}`;
  const list = document.createElement("ul");
  list.className = "kb-list";
  for (const h of hits) {
    const li = document.createElement("li");
    li.textContent = h;
    list.appendChild(li);
  }
  details.append(summary, list);
  wrap.appendChild(details);
  feed.scrollTop = feed.scrollHeight;
}

function showConfirm(pending) {
  if (!pending) {
    activeConfirmId = null;
    confirmCard.classList.add("hidden");
    return;
  }
  activeConfirmId = pending.id;
  confirmTool.textContent = pending.tool || "confirm_write";
  confirmPreview.textContent = pending.summary || pending.preview || "";
  confirmCard.classList.remove("hidden");
  setUIState("WAITING_APPROVAL");
}

async function resolveConfirm(approved) {
  if (!activeConfirmId) return;
  const id = activeConfirmId;
  activeConfirmId = null;
  confirmCard.classList.add("hidden");
  try {
    await fetch("/api/confirm", { method: "POST", headers: headers(), body: JSON.stringify({ id, approved }) });
  } finally {
    pollStatus();
  }
}

async function loadMemories() {
  try {
    const res = await fetch("/api/memories");
    if (!res.ok) return;
    const rows = (await res.json()).memories || [];
    memoryList.textContent = "";
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "memory-empty";
      empty.textContent = "No saved memories yet.";
      memoryList.appendChild(empty);
      return;
    }
    const groups = new Map();
    for (const r of rows) {
      const cat = r.category || "general";
      if (!groups.has(cat)) groups.set(cat, []);
      groups.get(cat).push(r);
    }
    for (const [cat, items] of groups.entries()) {
      const sec = document.createElement("div");
      const label = document.createElement("div");
      label.className = "mem-group-label";
      label.textContent = cat;
      sec.appendChild(label);
      for (const item of items) {
        const card = document.createElement("div");
        card.className = "mem-card";
        const text = document.createElement("span");
        text.className = "mem-card-text";
        text.textContent = item.content;
        const del = document.createElement("button");
        del.type = "button";
        del.className = "mem-del-btn";
        del.title = "Delete memory";
        del.setAttribute("aria-label", "Delete memory");
        del.textContent = "×";
        del.addEventListener("click", () => deleteMemory(item.id));
        card.append(text, del);
        sec.appendChild(card);
      }
      memoryList.appendChild(sec);
    }
  } catch (_e) {}
}

async function saveMemory(category, content) {
  inFlightCount += 1;
  schedulePoll();
  setTimeout(pollStatus, 80);
  try {
    const res = await fetch("/api/memories", {
      method: "POST",
      headers: headers(),
      body: JSON.stringify({ category, content }),
    });
    const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
    if (res.ok && data.ok) {
      await loadMemories();
      return { ok: true, data };
    }
    return { ok: false, data };
  } catch (err) {
    return { ok: false, data: { error: err.message } };
  } finally {
    inFlightCount = Math.max(0, inFlightCount - 1);
    await pollStatus();
    schedulePoll();
  }
}

async function deleteMemory(id) {
  inFlightCount += 1;
  schedulePoll();
  setTimeout(pollStatus, 80);
  try {
    const res = await fetch(`/api/memories/${id}`, {
      method: "DELETE",
      headers: headers(),
    });
    const data = await res.json().catch(() => ({ ok: false }));
    if (res.ok && data.ok) await loadMemories();
  } finally {
    inFlightCount = Math.max(0, inFlightCount - 1);
    await pollStatus();
    schedulePoll();
  }
}

function renderMemoryHint(category, content) {
  const chip = document.createElement("div");
  chip.className = "memory-hint-chip";
  const label = document.createElement("span");
  label.textContent = "Remember: ";
  const text = document.createElement("span");
  text.className = "memory-hint-text";
  text.textContent = `"${content}"`;
  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "hint-btn save";
  saveBtn.textContent = "Save";
  const dismissBtn = document.createElement("button");
  dismissBtn.type = "button";
  dismissBtn.className = "hint-btn";
  dismissBtn.textContent = "Dismiss";
  saveBtn.addEventListener("click", async () => {
    saveBtn.disabled = true;
    dismissBtn.disabled = true;
    const out = await saveMemory(category, content);
    if (out.ok) {
      chip.remove();
    } else {
      saveBtn.disabled = false;
      dismissBtn.disabled = false;
    }
  });
  dismissBtn.addEventListener("click", () => chip.remove());
  chip.append(label, text, saveBtn, dismissBtn);
  feed.appendChild(chip);
  feed.scrollTop = feed.scrollHeight;
}

function showWelcome() {
  feed.textContent = "";
  const w = document.createElement("div");
  w.className = "welcome-card";
  const t = document.createElement("p");
  t.className = "welcome-title";
  t.textContent = "Ready when you are.";
  const s = document.createElement("p");
  s.className = "welcome-sub";
  s.textContent = "Local-first chat, grounded project search, memory recall, and push-to-talk voice — all running on your machine.";
  w.append(t, s);
  feed.appendChild(w);
}

async function loadHistory() {
  try {
    const res = await fetch("/api/history", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const msgs = data.messages || [];
    if (!msgs.length) return;
    feed.textContent = "";
    for (const m of msgs) {
      const role = m.role === "user" ? "user" : "assistant";
      addBubble(role, m.content || "");
    }
  } catch (_e) {}
}

async function probeAvatar() {
  portraitFrame.classList.add("no-avatar");
  try {
    const res = await fetch("/api/avatar", { cache: "no-store" });
    if (!res.ok) return;
    const blob = await res.blob();
    portraitImg.src = URL.createObjectURL(blob);
    portraitFrame.classList.remove("no-avatar");
    modeToggle.classList.remove("hidden");
    applyPresence("portrait");
  } catch (_e) {}
}

async function consumeSSE(res, onEvent) {
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() || "";
    for (const blk of blocks) {
      let ev = "message";
      let dataRaw = "";
      for (const line of blk.split("\n")) {
        if (line.startsWith("event:")) ev = line.slice(6).trim();
        else if (line.startsWith("data:")) dataRaw += line.slice(5).trim();
      }
      if (!dataRaw) continue;
      let data = {};
      try { data = JSON.parse(dataRaw); } catch (_e) { continue; }
      onEvent(ev, data);
    }
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  const fast = inFlightCount > 0 || isListening || Boolean(activeConfirmId);
  pollTimer = setTimeout(async () => {
    await pollStatus();
    schedulePoll();
  }, fast ? 400 : 2000);
}

async function pollStatus() {
  try {
    const res = await fetch("/api/status");
    if (!res.ok) return;
    const s = await res.json();
    if (s.persona?.name && brandName) {
      brandName.textContent = s.persona.name;
      document.title = s.persona.name;
    }
    modelChip.textContent = s.model || "—";
    kbChip.textContent = `KB ${s.kb_count ?? 0}`;
    if (remChip) {
      const rc = Number(s.reminder_count || 0);
      remChip.textContent = `Reminders ${rc}`;
      remChip.classList.toggle("hidden", rc <= 0);
    }
    voiceStatus.textContent = s.voice?.ready ? "" : "no mic";
    voiceEngine.textContent = `${s.voice?.provider || "piper"}${s.voice?.single_voice ? " · single" : ""}`;
    voiceModel.textContent = (s.voice?.model || "—").replace(".onnx", "");
    lastPace = s.voice?.rate || `${Number(s.voice?.length_scale || 1.0).toFixed(1)}x`;
    stageInfo.textContent = `${activePresenceMode} · ${lastPace}`;

    if (!appliedServerUi && s.ui) {
      appliedServerUi = true;
      let saved = null;
      try { saved = localStorage.getItem("companion_theme"); } catch (_e) {}
      if (!saved && s.ui.theme) applyTheme(s.ui.theme);
    }

    setUIState(s.state);
    const pending = s.pending_confirmation || s.pending || null;
    if (pending) showConfirm(pending);
    else if (activeConfirmId) showConfirm(null);

    if (inFlightCount === 0 && s.last_voice && s.last_voice.ts > lastVoiceTs) {
      lastVoiceTs = s.last_voice.ts;
    }
  } catch (_e) {}
}

function activeLang() {
  const active = document.querySelector("[data-lang].active");
  const val = (active?.dataset.lang || voiceLang || "en").toLowerCase();
  voiceLang = val === "hinglish" ? "hinglish" : "en";
  return voiceLang;
}

async function sendChat(message) {
  if (!message || inFlightCount > 0) return;
  inFlightCount += 1;
  sendBtn.disabled = true;
  schedulePoll();

  addBubble("user", message);
  const assistant = addBubble("assistant", "");
  let fullText = "";
  const lang = activeLang();

  try {
    const res = await fetch("/api/chat", {
      method: "POST", headers: headers(),
      body: JSON.stringify({ message, think_mode: thinkMode, lang, language: lang }),
    });
    if (!res.ok || !res.body) {
      const errData = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
      assistant.wrap.className = "bubble error";
      assistant.body.textContent = errData.error || `HTTP ${res.status}`;
      return;
    }
    await consumeSSE(res, (ev, data) => {
      if (ev === "state") setUIState(data.state);
      else if (ev === "kb") attachKbChips(assistant.wrap, data.hits || []);
      else if (ev === "thinking") {
        if (data.notice) assistant.body.textContent = data.notice;
        else if (!fullText) assistant.body.textContent = "Thinking...";
      } else if (ev === "token") {
        fullText += data.text || "";
        renderFormattedText(assistant.body, fullText);
        feed.scrollTop = feed.scrollHeight;
      } else if (ev === "tool") {
        assistant.body.textContent = data.status === "running"
          ? `Running ${data.name}...`
          : `${data.name} (${data.status})\n${data.output || ""}`;
        feed.scrollTop = feed.scrollHeight;
      } else if (ev === "confirm") {
        showConfirm(data);
      } else if (ev === "memory_hint" && data.content) {
        renderMemoryHint(data.category || "personal", data.content);
      } else if (ev === "error") {
        assistant.wrap.className = "bubble error";
        assistant.body.textContent = data.message || "Error.";
      } else if (ev === "done") {
        if (!fullText && assistant.body.textContent === "Thinking...") renderFormattedText(assistant.body, data.reply || "(empty reply)");
        if (activeConfirmId) showConfirm(null);
      }
    });
    loadMemories();
  } catch (err) {
    assistant.wrap.className = "bubble error";
    assistant.body.textContent = `Request failed: ${err.message}`;
  } finally {
    inFlightCount = Math.max(0, inFlightCount - 1);
    sendBtn.disabled = false;
    pollStatus();
    schedulePoll();
  }
}

async function stopVoiceStream() {
  inFlightCount += 1;
  schedulePoll();
  let userBubble = null;
  let assistant = null;
  let fullText = "";

  try {
    const lang = activeLang();
    const res = await fetch("/api/voice/stop", { method: "POST", headers: headers(), body: JSON.stringify({ lang, language: lang }) });
    if (!res.ok || !res.body) {
      const errData = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
      addBubble("error", errData.error || `HTTP ${res.status}`);
      return;
    }
    await consumeSSE(res, (ev, data) => {
      if (ev === "state") setUIState(data.state);
      else if (ev === "transcript") {
        userBubble = addBubble("user", data.text || "");
        assistant = addBubble("assistant", "Thinking...");
      } else if (ev === "kb" && assistant) {
        attachKbChips(assistant.wrap, data.hits || []);
      } else if (ev === "memory_hint" && data.content) {
        renderMemoryHint(data.category || "personal", data.content);
      } else if (ev === "token") {
        if (!assistant) assistant = addBubble("assistant", "");
        fullText += data.text || "";
        renderFormattedText(assistant.body, fullText);
        feed.scrollTop = feed.scrollHeight;
      } else if (ev === "error") {
        const target = assistant || addBubble("error", "");
        target.wrap.className = "bubble error";
        target.body.textContent = data.message || "Voice error.";
      } else if (ev === "done") {
        lastVoiceTs = Date.now() / 1000 + 1;
        if (assistant && !fullText && assistant.body.textContent === "Thinking...") {
          renderFormattedText(assistant.body, data.reply || "(empty reply)");
        }
        if (userBubble || assistant) loadMemories();
      }
    });
  } catch (err) {
    addBubble("error", `Voice stop error: ${err.message}`);
  } finally {
    inFlightCount = Math.max(0, inFlightCount - 1);
    pollStatus();
    schedulePoll();
  }
}

confirmApprove.addEventListener("click", () => resolveConfirm(true));
confirmDeny.addEventListener("click", () => resolveConfirm(false));
memRefresh.addEventListener("click", loadMemories);
memAddToggle.addEventListener("click", () => {
  const hidden = memAddForm.classList.toggle("hidden");
  memAddToggle.setAttribute("aria-expanded", String(!hidden));
  if (!hidden) memAddInput.focus();
});
memAddForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const content = memAddInput.value.trim();
  const category = memAddCat.value;
  if (!content) return;
  const out = await saveMemory(category, content);
  if (out.ok) {
    memAddInput.value = "";
    memAddForm.classList.add("hidden");
    memAddToggle.setAttribute("aria-expanded", "false");
  }
});
newChatBtn.addEventListener("click", async () => {
  if (inFlightCount > 0) return;
  try {
    const res = await fetch("/api/session/new", { method: "POST", headers: headers(), body: JSON.stringify({}) });
    if (res.ok) showWelcome();
  } catch (_e) {}
});

document.querySelectorAll("[data-theme-btn]").forEach((btn) => btn.addEventListener("click", () => applyTheme(btn.dataset.themeBtn)));
document.querySelectorAll("[data-presence]").forEach((btn) => btn.addEventListener("click", () => applyPresence(btn.dataset.presence)));
document.querySelectorAll("[data-think]").forEach((btn) => btn.addEventListener("click", () => {
  thinkMode = btn.dataset.think;
  document.querySelectorAll("[data-think]").forEach((b) => b.classList.toggle("active", b === btn));
}));
document.querySelectorAll("[data-lang]").forEach((btn) => btn.addEventListener("click", () => {
  voiceLang = btn.dataset.lang;
  document.querySelectorAll("[data-lang]").forEach((b) => b.classList.toggle("active", b === btn));
}));

reindexBtn.addEventListener("click", async () => {
  reindexBtn.disabled = true;
  inFlightCount += 1;
  schedulePoll();
  const msg = addBubble("assistant", "Waiting for approval to re-index project knowledge...");
  try {
    const res = await fetch("/api/index", { method: "POST", headers: headers(), body: JSON.stringify({}) });
    const data = await res.json();
    msg.body.textContent = data.ok ? String(data.result || "Indexed.") : `Cancelled (${data.status || "denied"}): ${data.error || "Not approved."}`;
  } catch (err) {
    msg.wrap.className = "bubble error";
    msg.body.textContent = `Re-index failed: ${err.message}`;
  } finally {
    reindexBtn.disabled = false;
    inFlightCount = Math.max(0, inFlightCount - 1);
    await pollStatus();
    schedulePoll();
  }
});

pttBtn.addEventListener("click", async () => {
  if (!isListening) {
    try {
      if (currentState === "SPEAKING") {
        await fetch("/api/voice/interrupt", { method: "POST", headers: headers(), body: JSON.stringify({}) }).catch(() => {});
      }
      const lang = activeLang();
      const res = await fetch("/api/voice/start", { method: "POST", headers: headers(), body: JSON.stringify({ lang, language: lang }) });
      const data = await res.json();
      if (!res.ok) { addBubble("error", data.error || "Could not start recording."); return; }
      isListening = true;
      pttBtn.classList.add("listening");
      pttBtn.setAttribute("aria-pressed", "true");
      setUIState("LISTENING");
      schedulePoll();
    } catch (err) {
      addBubble("error", `Voice start error: ${err.message}`);
    }
  } else {
    isListening = false;
    pttBtn.classList.remove("listening");
    pttBtn.setAttribute("aria-pressed", "false");
    setUIState("THINKING");
    await stopVoiceStream();
  }
});

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const msg = input.value.trim();
  if (!msg) return;
  input.value = "";
  input.style.height = "auto";
  sendChat(msg);
});
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); }
});
input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = `${Math.min(132, input.scrollHeight)}px`;
});

let savedTheme = "midnight";
try { savedTheme = localStorage.getItem("companion_theme") || "midnight"; } catch (_e) {}
applyTheme(savedTheme);
probeAvatar();
loadHistory();
loadMemories();
pollStatus().then(schedulePoll);
