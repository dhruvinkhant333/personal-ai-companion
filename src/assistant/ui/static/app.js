import { AriaPresence } from "/static/presence.js";
import { createSettingsController } from "/static/settings.js";

const TOKEN = document.querySelector('meta[name="companion-token"]')?.getAttribute("content") || "";
const STATE_LABELS = {
  IDLE: "Ready",
  LISTENING: "Listening...",
  THINKING: "Thinking...",
  SPEAKING: "Speaking...",
  EXECUTING: "Working...",
  WAITING_APPROVAL: "Approval needed",
};

const appShell = document.getElementById("app-shell");
const roomStage = document.getElementById("room-stage");
const lifeSubtitle = document.getElementById("life-subtitle");
const brandDot = document.getElementById("brand-dot");
const brandName = document.getElementById("brand-name");
const entityQuickBar = document.getElementById("entity-quick-bar");
const statePill = document.getElementById("state-pill");
const cleanViewBtn = document.getElementById("clean-view-btn");
const restoreUiBtn = document.getElementById("restore-ui-btn");
const glassDrawer = document.getElementById("glass-drawer");
const drawerTitle = document.getElementById("drawer-title");
const drawerClose = document.getElementById("drawer-close");
const remBadge = document.getElementById("rem-badge");

const feed = document.getElementById("chat-feed");
const form = document.getElementById("chat-form");
const input = document.getElementById("chat-input");
const sendBtn = document.getElementById("send-btn");
const modelChip = document.getElementById("model-chip");
const kbChip = document.getElementById("kb-chip");
const voiceEngine = document.getElementById("voice-engine");
const stageInfo = document.getElementById("stage-info");
const voiceStatus = document.getElementById("voice-status");
const pttBtn = document.getElementById("ptt-btn");
const newChatBtn = document.getElementById("new-chat-btn");
const reindexBtn = document.getElementById("reindex-btn");

const memAddToggle = document.getElementById("mem-add-toggle");
const memAddForm = document.getElementById("mem-add-form");
const memAddCat = document.getElementById("mem-add-cat");
const memAddInput = document.getElementById("mem-add-input");
const memRefresh = document.getElementById("mem-refresh");
const memoryList = document.getElementById("memory-list");

const reflectBtn = document.getElementById("reflect-btn");
const reflectStatus = document.getElementById("reflect-status");
const learnedList = document.getElementById("learned-list");
const remRefresh = document.getElementById("rem-refresh");
const reminderList = document.getElementById("reminder-list");

const confirmCard = document.getElementById("confirm-card");
const confirmTool = document.getElementById("confirm-tool");
const confirmPreview = document.getElementById("confirm-preview");
const confirmApprove = document.getElementById("confirm-approve");
const confirmDeny = document.getElementById("confirm-deny");

AriaPresence.init(roomStage);

let thinkMode = "auto";
let voiceLang = "en";
try {
  const st = localStorage.getItem("companion_think_mode");
  if (st === "auto" || st === "on" || st === "off") thinkMode = st;
  const sl = localStorage.getItem("companion_lang");
  if (sl === "auto" || sl === "en" || sl === "hinglish") voiceLang = sl;
} catch (_e) {}
let isListening = false;
let currentState = "IDLE";
let inFlightCount = 0;
let activeConfirmId = null;
let pollTimer = null;
let appliedServerUi = false;
let openDrawerTab = null;

function headers() {
  return { "Content-Type": "application/json", "X-Companion-Token": TOKEN };
}

function activeLang() {
  const el = document.querySelector("[data-lang].active");
  const val = (el?.dataset.lang || voiceLang || "en").toLowerCase();
  voiceLang = (val === "hinglish" || val === "auto") ? val : "en";
  return voiceLang;
}

function applyEntitiesHud(entities, speakerId) {
  if (!Array.isArray(entities) || !entities.length) return;
  const active = entities.find((e) => e.id === speakerId) || entities[0];
  if (active) {
    brandName.textContent = active.name;
    document.title = active.name;
    if (brandDot) brandDot.dataset.accent = active.theme_preset?.accent || "amber";
  }
  if (!entityQuickBar) return;
  entityQuickBar.textContent = "";
  if (entities.length <= 1) {
    entityQuickBar.classList.add("hidden");
    return;
  }
  entityQuickBar.classList.remove("hidden");
  for (const e of entities) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = `ent-dot-btn${e.id === speakerId ? " active" : ""}`;
    b.textContent = e.name;
    b.title = e.kind === "pet" ? `Bring ${e.name} through a portal` : `Switch to ${e.name}`;
    b.addEventListener("click", () => settingsCtrl.summonEntity(e.id, e.kind === "pet" ? "portal" : "switch"));
    entityQuickBar.appendChild(b);
  }
}

const settingsCtrl = createSettingsController({
  appShell,
  headers,
  applyTheme: (t) => applyTheme(t),
  presence: AriaPresence,
  onWorldChange: (payload) => {
    AriaPresence.setWorld(payload);
    if (payload?.life) applyLifeSnapshot(payload.life);
    if (payload?.entities) applyEntitiesHud(payload.entities, payload.active_speaker);
  },
});
AriaPresence.onInteract((anchorId) => settingsCtrl.interactAnchor(anchorId));

function applyTheme(theme) {
  const clean = theme === "warm" ? "warm" : "midnight";
  document.documentElement.dataset.theme = clean;
  AriaPresence.setTheme(clean);
  settingsCtrl.syncThemeButtons(clean);
  try { localStorage.setItem("companion_theme", clean); } catch (_e) {}
}

function setUIState(st) {
  const clean = st || "IDLE";
  currentState = clean;
  statePill.dataset.state = clean;
  statePill.textContent = STATE_LABELS[clean] || clean;
  AriaPresence.setState(clean);
}

function applyLifeSnapshot(life) {
  if (!life) return;
  AriaPresence.setLife(life);
  if (AriaPresence.isPortrait && AriaPresence.isPortrait()) {
    lifeSubtitle.textContent = [life.local_time, "Portrait Focus"].filter(Boolean).join(" · ");
    return;
  }
  const act = life.activity ? life.activity.charAt(0).toUpperCase() + life.activity.slice(1) : "";
  lifeSubtitle.textContent = [life.local_time, life.place_label, act].filter(Boolean).join(" · ");
}

function setCleanView(on) {
  appShell.classList.toggle("clean-view", Boolean(on));
  if (on) closeDrawer();
}

function closeDrawer() {
  openDrawerTab = null;
  glassDrawer.classList.add("hidden");
  document.querySelectorAll("[data-drawer-tab]").forEach((b) => b.classList.remove("active"));
  if (AriaPresence.setEditMode) AriaPresence.setEditMode(false);
}

const DRAWER_TITLES = {
  memory: "Saved Memories",
  learned: "Learned & Episodes",
  reminders: "Reminders",
  settings: "Settings",
};

function switchDrawerTab(tab, allowToggle = false) {
  if (allowToggle && openDrawerTab === tab) { closeDrawer(); return; }
  openDrawerTab = tab;
  drawerTitle.textContent = DRAWER_TITLES[tab] || "Panel";
  glassDrawer.classList.remove("hidden");
  document.querySelectorAll("[data-drawer-tab]").forEach((b) => b.classList.toggle("active", b.dataset.drawerTab === tab));
  memAddToggle.classList.toggle("hidden", tab !== "memory");
  memRefresh.classList.toggle("hidden", tab !== "memory");
  reflectBtn.classList.toggle("hidden", tab !== "learned");
  remRefresh.classList.toggle("hidden", tab !== "reminders");
  for (const name of ["memory", "learned", "reminders", "settings"]) {
    document.getElementById(`tab-${name}`).classList.toggle("hidden", name !== tab);
  }
  if (tab === "memory") loadMemories();
  else if (tab === "learned") loadLearning();
  else if (tab === "reminders") loadReminders();
  else if (tab === "settings") { settingsCtrl.loadWorld(); settingsCtrl.loadAssistantSettings(); }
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

let activeBeatTimers = [];
let activeEditClose = null;

function closeActiveEditBox() {
  if (activeEditClose) {
    const fn = activeEditClose;
    activeEditClose = null;
    fn();
  }
}

function clearBeatTimers() {
  for (const id of activeBeatTimers) clearTimeout(id);
  activeBeatTimers = [];
}

function scheduleSilentBeats(beats) {
  clearBeatTimers();
  if (!Array.isArray(beats) || !beats.length) return;
  for (const b of beats) {
    if (!b || !b.expression) continue;
    const delay = Math.max(0, Number(b.time_ms) || 0);
    if (delay === 0) {
      AriaPresence.setExpression(b.expression, b.blend, { react: false });
    } else {
      const tid = setTimeout(() => {
        AriaPresence.setExpression(b.expression, b.blend, { react: false });
      }, delay);
      activeBeatTimers.push(tid);
    }
  }
}

async function submitStyleFeedback(payload) {
  const res = await fetch("/api/feedback", {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({ ok: false }));
  return { ok: res.ok && Boolean(data.ok), data };
}

function attachBubbleFeedback(bubble, meta) {
  if (!bubble?.wrap || !bubble.body || !meta?.userText || !meta?.replyText) return;
  const old = bubble.wrap.querySelector(".bubble-feedback");
  if (old) old.remove();
  const bar = document.createElement("div");
  bar.className = "bubble-feedback";
  const upBtn = document.createElement("button");
  upBtn.type = "button";
  upBtn.className = "fb-btn";
  upBtn.textContent = "👍";
  upBtn.title = "Save as good style example";
  upBtn.setAttribute("aria-label", "Upvote reply style");
  const editBtn = document.createElement("button");
  editBtn.type = "button";
  editBtn.className = "fb-btn";
  editBtn.textContent = "✏️";
  editBtn.title = "Edit reply to teach Aria your style";
  editBtn.setAttribute("aria-label", "Edit reply style");
  const status = document.createElement("span");
  status.className = "fb-status";
  let statusTimer = null;
  const showStatus = (msg) => {
    clearTimeout(statusTimer);
    status.textContent = msg;
    bar.classList.add("has-status");
    statusTimer = setTimeout(() => { status.textContent = ""; bar.classList.remove("has-status"); }, 1800);
  };
  upBtn.addEventListener("click", async () => {
    upBtn.disabled = true;
    const out = await submitStyleFeedback({
      action: "upvote",
      user_text: meta.userText,
      assistant_reply: meta.replyText,
      lang: meta.lang || activeLang(),
      vibe: meta.vibe || "",
    });
    upBtn.disabled = false;
    showStatus(out.ok ? "Saved" : "Failed");
  });
  editBtn.addEventListener("click", () => {
    if (bar.classList.contains("editing")) {
      closeActiveEditBox();
      return;
    }
    closeActiveEditBox();
    bar.classList.add("editing");
    const box = document.createElement("div");
    box.className = "feedback-edit-box";
    const ta = document.createElement("textarea");
    ta.value = meta.replyText;
    const acts = document.createElement("div");
    acts.className = "feedback-edit-actions";
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "fb-btn";
    cancelBtn.textContent = "Cancel";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "fb-btn";
    saveBtn.textContent = "Save";
    const closeBox = () => {
      box.remove();
      bar.classList.remove("editing");
      if (activeEditClose === closeBox) activeEditClose = null;
    };
    activeEditClose = closeBox;
    cancelBtn.addEventListener("click", closeBox);
    saveBtn.addEventListener("click", async () => {
      const edited = ta.value.trim();
      if (!edited) {
        closeBox();
        return;
      }
      saveBtn.disabled = true;
      cancelBtn.disabled = true;
      let out = { ok: false };
      try {
        out = await submitStyleFeedback({
          action: "edit",
          user_text: meta.userText,
          assistant_reply: meta.replyText,
          edited_reply: edited,
          lang: meta.lang || activeLang(),
          vibe: meta.vibe || "",
        });
      } catch (_err) {
        out = { ok: false };
      } finally {
        saveBtn.disabled = false;
        cancelBtn.disabled = false;
      }
      if (out.ok) {
        meta.replyText = edited;
        renderFormattedText(bubble.body, edited);
        closeBox();
        showStatus("Saved");
      } else {
        showStatus("Save failed");
      }
    });
    acts.append(cancelBtn, saveBtn);
    box.append(ta, acts);
    bubble.wrap.appendChild(box);
    ta.focus();
  });
  bar.append(upBtn, editBtn, status);
  bubble.wrap.appendChild(bar);
}

function addBubble(role, text = "") {
  const w = feed.querySelector(".welcome-card");
  if (w) w.remove();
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

function showWelcome() {
  feed.textContent = "";
  const w = document.createElement("div");
  w.className = "welcome-card";
  const t = document.createElement("p");
  t.className = "welcome-title";
  t.textContent = "Ready when you are.";
  const s = document.createElement("p");
  s.className = "welcome-sub";
  s.textContent = "Local-first chat, grounded project search, living memory, and voice — all on your machine.";
  w.append(t, s);
  feed.appendChild(w);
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

async function runConfirmedAction(url, method, body) {
  inFlightCount += 1;
  schedulePoll();
  setTimeout(pollStatus, 80);
  try {
    const opts = { method, headers: headers() };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
    return { ok: Boolean(res.ok && data.ok), data };
  } catch (err) {
    return { ok: false, data: { error: err.message } };
  } finally {
    inFlightCount = Math.max(0, inFlightCount - 1);
    await pollStatus();
    schedulePoll();
  }
}

async function loadScenes() {
  try {
    const res = await fetch("/api/scenes", { cache: "no-store" });
    if (res.ok) AriaPresence.setCustomScenes((await res.json()).scenes || []);
  } catch (_e) {}
}

async function loadLife() {
  try {
    const res = await fetch("/api/life", { cache: "no-store" });
    if (res.ok) applyLifeSnapshot(await res.json());
  } catch (_e) {}
}

async function loadHistory() {
  try {
    const res = await fetch("/api/history", { cache: "no-store" });
    if (!res.ok) return;
    const msgs = (await res.json()).messages || [];
    if (!msgs.length) return;
    feed.textContent = "";
    let lastUserText = "";
    for (const m of msgs) {
      const role = m.role === "user" ? "user" : "assistant";
      const content = m.content || "";
      const b = addBubble(role, content);
      if (role === "user") lastUserText = content;
      else if (lastUserText && content) attachBubbleFeedback(b, { userText: lastUserText, replyText: content, lang: activeLang(), vibe: "" });
    }
  } catch (_e) {}
}

async function loadMemories() {
  try {
    const res = await fetch("/api/memories", { cache: "no-store" });
    if (!res.ok) return;
    const rows = (await res.json()).memories || [];
    memoryList.textContent = "";
    if (!rows.length) {
      const e = document.createElement("div");
      e.className = "empty-note";
      e.textContent = "No saved memories yet.";
      memoryList.appendChild(e);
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
      label.className = "group-label";
      label.textContent = cat;
      sec.appendChild(label);
      for (const item of items) {
        const card = document.createElement("div");
        card.className = "item-card";
        const row = document.createElement("div");
        row.className = "item-row";
        const text = document.createElement("span");
        text.className = "item-text";
        text.textContent = item.content;
        const del = document.createElement("button");
        del.type = "button";
        del.className = "item-del-btn";
        del.title = "Delete memory";
        del.setAttribute("aria-label", "Delete memory");
        del.textContent = "×";
        del.addEventListener("click", async () => {
          const out = await runConfirmedAction(`/api/memories/${item.id}`, "DELETE");
          if (out.ok) loadMemories();
        });
        row.append(text, del);
        card.appendChild(row);
        sec.appendChild(card);
      }
      memoryList.appendChild(sec);
    }
  } catch (_e) {}
}

async function loadLearning() {
  try {
    const res = await fetch("/api/learning", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    const lessons = data.lessons || [];
    const episodes = data.episodes || [];
    learnedList.textContent = "";
    if (!lessons.length && !episodes.length) {
      const e = document.createElement("div");
      e.className = "empty-note";
      e.textContent = "No learned lessons or episodes yet.";
      learnedList.appendChild(e);
      return;
    }
    if (lessons.length) {
      const lbl = document.createElement("div");
      lbl.className = "group-label";
      lbl.textContent = "Active Lessons";
      learnedList.appendChild(lbl);
      for (const l of lessons) {
        const card = document.createElement("div");
        card.className = "item-card";
        const row = document.createElement("div");
        row.className = "item-row";
        const txt = document.createElement("span");
        txt.className = "item-text";
        txt.textContent = l.lesson;
        const forget = document.createElement("button");
        forget.type = "button";
        forget.className = "hud-btn";
        forget.textContent = "Forget";
        forget.addEventListener("click", async () => {
          const out = await runConfirmedAction(`/api/learning/lessons/${l.id}`, "DELETE");
          if (out.ok) loadLearning();
        });
        row.append(txt, forget);
        const meta = document.createElement("div");
        meta.className = "item-meta mono";
        const tChip = document.createElement("span");
        tChip.className = "tag-chip";
        tChip.textContent = l.topic_key;
        const cChip = document.createElement("span");
        cChip.className = "tag-chip";
        cChip.textContent = `${Math.round(Number(l.confidence || 0) * 100)}%`;
        meta.append(tChip, cChip);
        if (l.when_tags) {
          const wChip = document.createElement("span");
          wChip.className = "tag-chip";
          wChip.textContent = l.when_tags;
          meta.appendChild(wChip);
        }
        card.append(row, meta);
        learnedList.appendChild(card);
      }
    }
    if (episodes.length) {
      const lbl = document.createElement("div");
      lbl.className = "group-label";
      lbl.textContent = "Recent Episodes";
      learnedList.appendChild(lbl);
      for (const ep of episodes) {
        const card = document.createElement("div");
        card.className = "item-card";
        const txt = document.createElement("div");
        txt.className = "item-text";
        txt.textContent = ep.summary;
        const meta = document.createElement("div");
        meta.className = "item-meta mono";
        meta.textContent = [ep.mood, ep.topics].filter(Boolean).join(" · ") || ep.session_id;
        card.append(txt, meta);
        learnedList.appendChild(card);
      }
    }
  } catch (_e) {}
}

async function loadReminders() {
  try {
    const res = await fetch("/api/reminders", { cache: "no-store" });
    if (!res.ok) return;
    const rows = (await res.json()).reminders || [];
    reminderList.textContent = "";
    if (!rows.length) {
      const e = document.createElement("div");
      e.className = "empty-note";
      e.textContent = "No pending reminders.";
      reminderList.appendChild(e);
      return;
    }
    for (const r of rows) {
      const card = document.createElement("div");
      card.className = "item-card";
      const txt = document.createElement("div");
      txt.className = "item-text";
      txt.textContent = r.label;
      const meta = document.createElement("div");
      meta.className = "item-meta mono";
      meta.textContent = `#${r.id} · ${String(r.due_at || "").replace("T", " ").slice(0, 16)} UTC`;
      card.append(txt, meta);
      reminderList.appendChild(card);
    }
  } catch (_e) {}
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
    saveBtn.disabled = dismissBtn.disabled = true;
    const out = await runConfirmedAction("/api/memories", "POST", { category, content });
    if (out.ok) { chip.remove(); loadMemories(); }
    else { saveBtn.disabled = dismissBtn.disabled = false; }
  });
  dismissBtn.addEventListener("click", () => chip.remove());
  chip.append(label, text, saveBtn, dismissBtn);
  feed.appendChild(chip);
  feed.scrollTop = feed.scrollHeight;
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
    if (s.persona?.name) { brandName.textContent = s.persona.name; document.title = s.persona.name; }
    if (modelChip) modelChip.textContent = s.model || "—";
    if (kbChip) kbChip.textContent = `KB ${s.kb_count ?? 0}`;
    const infoKbEl = document.getElementById("info-kb");
    if (infoKbEl) infoKbEl.textContent = `KB ${s.kb_count ?? 0}`;
    const rc = Number(s.reminder_count || 0);
    remBadge.textContent = String(rc);
    remBadge.classList.toggle("hidden", rc <= 0);
    if (voiceStatus) voiceStatus.textContent = s.voice?.ready ? "" : "no mic";
    if (voiceEngine) voiceEngine.textContent = s.voice?.provider || "piper";
    if (stageInfo) stageInfo.textContent = s.voice?.rate || `${Number(s.voice?.length_scale || 1.0).toFixed(1)}x`;
    if (s.life) applyLifeSnapshot(s.life);
    if (s.entities) applyEntitiesHud(s.entities, s.active_speaker);
    if (!appliedServerUi && s.ui) {
      appliedServerUi = true;
      let saved = null;
      try { saved = localStorage.getItem("companion_theme"); } catch (_e) {}
      if (!saved && s.ui.theme) applyTheme(s.ui.theme);
      if (s.ui.stage_mode) {
        settingsCtrl.syncStageMode(s.ui.stage_mode);
        if (s.life) applyLifeSnapshot(s.life);
      }
      if (s.ui.language) {
        let savedLang = null;
        try { savedLang = localStorage.getItem("companion_lang"); } catch (_e) {}
        if (!savedLang && (s.ui.language === "auto" || s.ui.language === "en" || s.ui.language === "hinglish")) {
          voiceLang = s.ui.language;
          document.querySelectorAll("[data-lang]").forEach((x) => x.classList.toggle("active", x.dataset.lang === voiceLang));
        }
      }
    }
    setUIState(s.state);
    const pending = s.pending_confirmation || s.pending || null;
    if (pending) showConfirm(pending);
    else if (activeConfirmId) showConfirm(null);
  } catch (_e) {}
}

async function sendChat(message) {
  if (!message || inFlightCount > 0) return;
  closeActiveEditBox();
  clearBeatTimers();
  inFlightCount += 1;
  sendBtn.disabled = true;
  schedulePoll();
  addBubble("user", message);
  const assistant = addBubble("assistant", "");
  let fullText = "";
  let isReplay = false;
  let voicePending = false;
  let audioStarted = false;
  let revealed = false;
  let turnLang = activeLang();
  let turnVibe = "";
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
      else if (ev === "camera") AriaPresence.setViewMode(data.mode, { locked: Boolean(data.locked ?? (data.mode === "closeup")) });
      else if (ev === "voice_pending") {
        voicePending = true;
        if (data.lang) turnLang = data.lang;
        if (data.vibe) turnVibe = data.vibe;
        if (!fullText) assistant.body.textContent = "Thinking...";
      } else if (ev === "expression") {
        AriaPresence.setExpression(data.name, data.blend);
        if (String(data.name || "").toLowerCase() !== "thinking") AriaPresence.triggerReaction(3200);
      } else if (ev === "expression_beats") {
        if (!voicePending) scheduleSilentBeats(data.beats || []);
      } else if (ev === "mouth") AriaPresence.setAudioLevel(data.level);
      else if (ev === "audio_start") {
        clearBeatTimers();
        const finalTxt = (typeof data.text === "string" && data.text) ? data.text : fullText;
        if (finalTxt) fullText = finalTxt;
        voicePending = false;
        audioStarted = true;
        setUIState("SPEAKING");
        if (!isReplay && !revealed && finalTxt) {
          revealed = true;
          if (settingsCtrl.isVoiceSyncEnabled()) revealSyncedText(assistant.body, finalTxt, data);
          else {
            renderFormattedText(assistant.body, finalTxt);
            feed.scrollTop = feed.scrollHeight;
          }
        }
      } else if (ev === "audio_end" || ev === "audio_error") {
        AriaPresence.setAudioLevel(0);
        if (activeRevealCancel) activeRevealCancel();
        if (voicePending && fullText && !revealed) {
          voicePending = false;
          revealed = true;
          renderFormattedText(assistant.body, fullText);
          feed.scrollTop = feed.scrollHeight;
        }
        if (isReplay && ev === "audio_end") assistant.wrap.remove();
        else if (isReplay && ev === "audio_error") {
          assistant.wrap.className = "bubble error";
          assistant.body.textContent = data.message || "Could not play audio.";
        }
      } else if (ev === "kb") attachKbChips(assistant.wrap, data.hits || []);
      else if (ev === "thinking") {
        if (data.notice) assistant.body.textContent = data.notice;
        else if (!fullText) assistant.body.textContent = "Thinking...";
      } else if (ev === "world") {
        AriaPresence.setWorld(data);
        settingsCtrl.renderWorld(data);
        if (data.life) applyLifeSnapshot(data.life);
        if (data.entities) applyEntitiesHud(data.entities, data.active_speaker);
      } else if (ev === "token") {
        if (data.replay) {
          isReplay = true;
          assistant.body.textContent = "Speaking...";
          return;
        }
        fullText += data.text || "";
        if (voicePending && !audioStarted) {
          if (assistant.body.textContent !== "Thinking...") assistant.body.textContent = "Thinking...";
          return;
        }
        if (!revealed) {
          renderFormattedText(assistant.body, fullText);
          feed.scrollTop = feed.scrollHeight;
        }
      } else if (ev === "tool") {
        assistant.body.textContent = data.status === "running"
          ? `Running ${data.name || data.tool}...`
          : `${data.name || data.tool} (${data.status})\n${data.output || ""}`;
        feed.scrollTop = feed.scrollHeight;
      } else if (ev === "confirm") showConfirm(data);
      else if (ev === "memory_hint" && data.content) renderMemoryHint(data.category || "personal", data.content);
      else if (ev === "error") {
        assistant.wrap.className = "bubble error";
        assistant.body.textContent = data.message || "Error.";
      } else if (ev === "done") {
        if (data.lang) turnLang = data.lang;
        if (data.vibe) turnVibe = data.vibe;
        if (isReplay && assistant.wrap.isConnected) assistant.wrap.remove();
        else {
          const finalReply = fullText || data.reply || "";
          if (voicePending && finalReply && !revealed) {
            voicePending = false;
            revealed = true;
            renderFormattedText(assistant.body, finalReply);
            feed.scrollTop = feed.scrollHeight;
          } else if (!fullText && assistant.body.textContent === "Thinking...") {
            renderFormattedText(assistant.body, data.reply || "(empty reply)");
          }
          if (finalReply && !assistant.wrap.classList.contains("error")) {
            attachBubbleFeedback(assistant, { userText: data.user_text || message, replyText: finalReply, lang: turnLang, vibe: turnVibe });
          }
        }
        if (activeConfirmId) showConfirm(null);
      }
    });
    if (openDrawerTab === "memory") loadMemories();
    if (openDrawerTab === "reminders") loadReminders();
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

let activeRevealCancel = null;

function revealSyncedText(target, fullText, meta, onDone) {
  if (activeRevealCancel) activeRevealCancel();
  const text = String(fullText || "");
  if (!text) { target.textContent = ""; if (onDone) onDone(); return; }
  const cues = Array.isArray(meta?.cues) && meta.cues.length ? meta.cues : null;
  const beats = Array.isArray(meta?.expression_beats) && meta.expression_beats.length ? meta.expression_beats : null;
  const durMs = Number(meta?.duration_ms) || 0;
  const cps = Math.max(8, Number(meta?.chars_per_sec) || 15);
  const LEAD_MS = 40;
  const t0 = performance.now();
  let cancelled = false;
  let rafId = 0;
  let cueIdx = 0;
  let beatIdx = 0;
  let lastCharEnd = 0;
  const finishNow = () => {
    if (cancelled) return;
    cancelled = true;
    if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
    renderFormattedText(target, text);
    feed.scrollTop = feed.scrollHeight;
    if (activeRevealCancel === finishNow) activeRevealCancel = null;
    if (onDone) onDone();
  };
  activeRevealCancel = finishNow;
  target.textContent = "";
  const step = () => {
    if (cancelled) return;
    const elapsed = performance.now() - t0 + LEAD_MS;
    if (beats) {
      while (beatIdx < beats.length && Number(beats[beatIdx]?.time_ms || 0) <= elapsed) {
        const b = beats[beatIdx];
        if (b?.expression) AriaPresence.setExpression(b.expression, b.blend, { react: false });
        beatIdx += 1;
      }
    }
    let targetCharEnd = lastCharEnd;
    if (cues) {
      while (cueIdx < cues.length && Number(cues[cueIdx].start_ms) <= elapsed) {
        const end = Math.min(text.length, Math.max(0, Number(cues[cueIdx].char_end) || 0));
        if (end > targetCharEnd) targetCharEnd = end;
        cueIdx += 1;
      }
      if (targetCharEnd > lastCharEnd) {
        lastCharEnd = targetCharEnd;
        renderFormattedText(target, text.slice(0, lastCharEnd));
        feed.scrollTop = feed.scrollHeight;
      }
      if (lastCharEnd >= text.length || (cueIdx >= cues.length && durMs > 0 && elapsed >= durMs)) {
        finishNow();
        return;
      }
    } else {
      const totalMs = durMs > 0 ? durMs : Math.max(120, (text.length / cps) * 1000);
      const frac = Math.min(1, Math.max(0, elapsed / totalMs));
      const idx = Math.min(text.length, Math.ceil(frac * text.length));
      if (idx > lastCharEnd) {
        lastCharEnd = idx;
        renderFormattedText(target, text.slice(0, lastCharEnd));
        feed.scrollTop = feed.scrollHeight;
      }
      if (lastCharEnd >= text.length) {
        finishNow();
        return;
      }
    }
    rafId = requestAnimationFrame(step);
  };
  rafId = requestAnimationFrame(step);
}

async function stopVoiceStream() {
  closeActiveEditBox();
  clearBeatTimers();
  inFlightCount += 1;
  schedulePoll();
  let assistant = null;
  let fullText = "";
  let lastTranscript = "";
  const syncText = settingsCtrl.isVoiceSyncEnabled();
  let voicePending = syncText;
  let audioStarted = !syncText;
  let revealed = false;
  let syncTimer = null;
  const flushInstant = () => {
    clearTimeout(syncTimer);
    if (activeRevealCancel) activeRevealCancel();
    voicePending = false;
    if (!audioStarted) audioStarted = true;
    revealed = true;
    if (assistant && fullText) { renderFormattedText(assistant.body, fullText); feed.scrollTop = feed.scrollHeight; }
  };
  const startSynced = (meta) => {
    clearTimeout(syncTimer);
    if (revealed) return;
    const finalTxt = (typeof meta?.text === "string" && meta.text) ? meta.text : fullText;
    if (finalTxt) fullText = finalTxt;
    voicePending = false;
    audioStarted = true;
    revealed = true;
    setUIState("SPEAKING");
    if (assistant && finalTxt) {
      if (syncText) revealSyncedText(assistant.body, finalTxt, meta);
      else { renderFormattedText(assistant.body, finalTxt); feed.scrollTop = feed.scrollHeight; }
    }
  };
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
      else if (ev === "camera") AriaPresence.setViewMode(data.mode, { locked: Boolean(data.locked ?? (data.mode === "closeup")) });
      else if (ev === "expression") {
        AriaPresence.setExpression(data.name, data.blend);
        if (String(data.name || "").toLowerCase() !== "thinking") AriaPresence.triggerReaction(3200);
      }
      else if (ev === "mouth") AriaPresence.setAudioLevel(data.level);
      else if (ev === "transcript") {
        lastTranscript = data.text || "";
        addBubble("user", lastTranscript);
        assistant = addBubble("assistant", "Thinking...");
      } else if (ev === "kb" && assistant) attachKbChips(assistant.wrap, data.hits || []);
      else if (ev === "memory_hint" && data.content) renderMemoryHint(data.category || "personal", data.content);
      else if (ev === "audio_start") startSynced(data);
      else if (ev === "audio_end") { AriaPresence.setAudioLevel(0); flushInstant(); }
      else if (ev === "audio_error") { AriaPresence.setAudioLevel(0); flushInstant(); }
      else if (ev === "tool" && assistant) {
        assistant.body.textContent = data.status === "running"
          ? `Running ${data.name || data.tool}...`
          : `${data.name || data.tool} (${data.status})\n${data.output || ""}`;
      } else if (ev === "world") {
        AriaPresence.setWorld(data);
        settingsCtrl.renderWorld(data);
        if (data.life) applyLifeSnapshot(data.life);
        if (data.entities) applyEntitiesHud(data.entities, data.active_speaker);
      } else if (ev === "token") {
        if (!assistant) assistant = addBubble("assistant", "");
        fullText += data.text || "";
        if (!voicePending && audioStarted && !revealed) {
          renderFormattedText(assistant.body, fullText);
          feed.scrollTop = feed.scrollHeight;
        } else if (voicePending && !audioStarted && !syncTimer) {
          syncTimer = setTimeout(flushInstant, 10000);
        }
      } else if (ev === "error") {
        flushInstant();
        const target = assistant || addBubble("error", "");
        target.wrap.className = "bubble error";
        target.body.textContent = data.message || "Voice error.";
      } else if (ev === "done") {
        AriaPresence.setAudioLevel(0);
        if (!revealed && fullText) flushInstant();
        if (assistant && !fullText && assistant.body.textContent === "Thinking...") renderFormattedText(assistant.body, data.reply || "(empty reply)");
        const finalVReply = fullText || data.reply || "";
        if (assistant && finalVReply && (data.transcript || lastTranscript) && !assistant.wrap.classList.contains("error")) {
          attachBubbleFeedback(assistant, {
            userText: data.transcript || lastTranscript,
            replyText: finalVReply,
            lang: data.lang || activeLang(),
            vibe: data.vibe || "",
          });
        }
        if (openDrawerTab === "memory") loadMemories();
      }
    });
  } catch (err) {
    flushInstant();
    addBubble("error", `Voice stop error: ${err.message}`);
  } finally {
    clearTimeout(syncTimer);
    inFlightCount = Math.max(0, inFlightCount - 1);
    pollStatus();
    schedulePoll();
  }
}

// Event bindings
confirmApprove.addEventListener("click", () => resolveConfirm(true));
confirmDeny.addEventListener("click", () => resolveConfirm(false));
cleanViewBtn.addEventListener("click", () => setCleanView(true));
restoreUiBtn.addEventListener("click", () => setCleanView(false));
drawerClose.addEventListener("click", closeDrawer);
document.querySelectorAll("[data-drawer-tab]").forEach((b) => b.addEventListener("click", () => switchDrawerTab(b.dataset.drawerTab, true)));
settingsCtrl.bind();
document.querySelectorAll("[data-think]").forEach((x) => x.classList.toggle("active", x.dataset.think === thinkMode));
document.querySelectorAll("[data-think]").forEach((b) => b.addEventListener("click", () => {
  thinkMode = b.dataset.think;
  try { localStorage.setItem("companion_think_mode", thinkMode); } catch (_e) {}
  document.querySelectorAll("[data-think]").forEach((x) => x.classList.toggle("active", x === b));
}));
document.querySelectorAll("[data-lang]").forEach((x) => x.classList.toggle("active", x.dataset.lang === voiceLang));
document.querySelectorAll("[data-lang]").forEach((b) => b.addEventListener("click", () => {
  voiceLang = b.dataset.lang;
  try { localStorage.setItem("companion_lang", voiceLang); } catch (_e) {}
  document.querySelectorAll("[data-lang]").forEach((x) => x.classList.toggle("active", x === b));
}));

memRefresh.addEventListener("click", loadMemories);
remRefresh.addEventListener("click", loadReminders);
memAddToggle.addEventListener("click", () => {
  const hidden = memAddForm.classList.toggle("hidden");
  memAddToggle.setAttribute("aria-expanded", String(!hidden));
  if (!hidden) memAddInput.focus();
});
memAddForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const content = memAddInput.value.trim();
  if (!content) return;
  const out = await runConfirmedAction("/api/memories", "POST", { category: memAddCat.value, content });
  if (out.ok) { memAddInput.value = ""; memAddForm.classList.add("hidden"); memAddToggle.setAttribute("aria-expanded", "false"); loadMemories(); }
});
reflectBtn.addEventListener("click", async () => {
  reflectBtn.disabled = true;
  reflectStatus.classList.remove("hidden");
  reflectStatus.textContent = "Reflecting on current session...";
  try {
    const res = await fetch("/api/learn/reflect", { method: "POST", headers: headers(), body: JSON.stringify({}) });
    const data = await res.json();
    reflectStatus.textContent = data.status === "ok"
      ? `Saved ${(data.lessons_saved || []).length} lesson(s).`
      : `Skipped (${data.reason || "error"}).`;
    await loadLearning();
  } catch (err) {
    reflectStatus.textContent = `Reflection failed: ${err.message}`;
  } finally {
    reflectBtn.disabled = false;
  }
});
newChatBtn.addEventListener("click", async () => {
  if (inFlightCount > 0) return;
  try {
    const res = await fetch("/api/session/new", { method: "POST", headers: headers(), body: JSON.stringify({}) });
    if (res.ok) {
      showWelcome();
      AriaPresence.triggerGreeting();
      setTimeout(() => { if (openDrawerTab === "learned") loadLearning(); }, 1800);
    }
  } catch (_e) {}
});
reindexBtn.addEventListener("click", async () => {
  reindexBtn.disabled = true;
  const msg = addBubble("assistant", "Waiting for approval to re-index project knowledge...");
  const out = await runConfirmedAction("/api/index", "POST", {});
  msg.body.textContent = out.ok ? String(out.data.result || "Indexed.") : `Cancelled (${out.data.status || "denied"}): ${out.data.error || "Not approved."}`;
  reindexBtn.disabled = false;
});
roomStage.addEventListener("dblclick", () => AriaPresence.toggleViewMode());
pttBtn.addEventListener("click", async () => {
  closeActiveEditBox();
  clearBeatTimers();
  if (activeRevealCancel) activeRevealCancel();
  if (!isListening) {
    try {
      if (currentState === "SPEAKING") {
        AriaPresence.setAudioLevel(0);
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
  closeActiveEditBox();
  clearBeatTimers();
  if (activeRevealCancel) activeRevealCancel();
  const msg = input.value.trim();
  if (!msg) return;
  input.value = "";
  input.style.height = "auto";
  sendChat(msg);
});
input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); form.requestSubmit(); } });
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = `${Math.min(120, input.scrollHeight)}px`; });

let savedTheme = "midnight";
try { savedTheme = localStorage.getItem("companion_theme") || "midnight"; } catch (_e) {}
applyTheme(savedTheme);
settingsCtrl.loadGlassSettings();
loadScenes();
settingsCtrl.loadWorld();
loadLife();
setInterval(loadLife, 60000);
loadHistory();
pollStatus().then(schedulePoll);
