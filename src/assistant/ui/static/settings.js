// Unified Settings controller (Glass, Worlds + Edit Scene, Assistant + App Permissions Modal).

const GLASS_DEFAULTS = { panelOpacity: 36, glassBlur: 18, bubbleOpacity: 56, textOpacity: 100 };
const GLASS_STORAGE_KEY = "companion_glass";

function clampNum(val, min, max, fallback) {
  const n = Number(val);
  return Number.isFinite(n) ? Math.min(max, Math.max(min, Math.round(n))) : fallback;
}

export function createSettingsController({ appShell, headers, applyTheme, onWorldChange, presence }) {
  const glassOpacityRange = document.getElementById("glass-opacity-range");
  const glassOpacityVal = document.getElementById("glass-opacity-val");
  const glassBlurRange = document.getElementById("glass-blur-range");
  const glassBlurVal = document.getElementById("glass-blur-val");
  const bubbleOpacityRange = document.getElementById("bubble-opacity-range");
  const bubbleOpacityVal = document.getElementById("bubble-opacity-val");
  const textOpacityRange = document.getElementById("text-opacity-range");
  const textOpacityVal = document.getElementById("text-opacity-val");
  const glassResetBtn = document.getElementById("glass-reset-btn");

  const worldsLevelSwitch = document.getElementById("worlds-level-switch");
  const worldsControlsWrap = document.getElementById("worlds-controls-wrap");
  const worldsLevelEdit = document.getElementById("worlds-level-edit");
  const worldEditOpen = document.getElementById("world-edit-open");
  const worldEditBack = document.getElementById("world-edit-back");
  const worldEditTitle = document.getElementById("world-edit-title");
  const worldAutoToggle = document.getElementById("world-auto-toggle");
  const world3dRow = document.getElementById("world-3d-row");
  const world3dToggle = document.getElementById("world-3d-toggle");
  const worldGlbBadge = document.getElementById("world-glb-badge");
  const worldFoldersOnlyToggle = document.getElementById("world-folders-only-toggle");
  const worldPlacesGrid = document.getElementById("world-places-grid");
  const worldAnchorsGrid = document.getElementById("world-anchors-grid");
  const worldDesc = document.getElementById("world-desc");
  const worldPinBtn = document.getElementById("world-pin-btn");
  const worldScanBtn = document.getElementById("world-scan-btn");
  const world3dCalib = document.getElementById("world-3d-calib");
  const worldFloorRange = document.getElementById("world-floor-range");
  const worldFloorVal = document.getElementById("world-floor-val");
  const worldView3dSave = document.getElementById("world-view3d-save");
  const worldView3dReset = document.getElementById("world-view3d-reset");
  const worldHideBtn = document.getElementById("world-hide-btn");
  const worldRestoreBtn = document.getElementById("world-restore-btn");
  const worldScanNote = document.getElementById("world-scan-note");

  const pinHint = document.getElementById("pin-hint");
  const pinHintCancel = document.getElementById("pin-hint-cancel");
  const pinForm = document.getElementById("pin-form");
  const pinLabelInput = document.getElementById("pin-label-input");
  const pinActivityInput = document.getElementById("pin-activity-input");
  const pinCancelBtn = document.getElementById("pin-cancel-btn");

  const appsManageBtn = document.getElementById("apps-manage-btn");
  const appsSummaryCounts = document.getElementById("apps-summary-counts");
  const appsModalBackdrop = document.getElementById("apps-modal-backdrop");
  const appsModalClose = document.getElementById("apps-modal-close");
  const appsSearchInput = document.getElementById("apps-search-input");
  const appsModalList = document.getElementById("apps-modal-list");
  const appsAddForm = document.getElementById("apps-add-form");
  const appsAddName = document.getElementById("apps-add-name");
  const appsAddBin = document.getElementById("apps-add-bin");
  const appsAddPerm = document.getElementById("apps-add-perm");
  const appsAddError = document.getElementById("apps-add-error");

  const entitiesManageBtn = document.getElementById("entities-manage-btn");
  const entitiesSummaryNames = document.getElementById("entities-summary-names");
  const entitiesModalBackdrop = document.getElementById("entities-modal-backdrop");
  const entitiesModalClose = document.getElementById("entities-modal-close");
  const entitiesModalList = document.getElementById("entities-modal-list");
  const voiceSyncToggle = document.getElementById("voice-sync-toggle");
  const thinkingFillersToggle = document.getElementById("thinking-fillers-toggle");

  const infoModel = document.getElementById("info-model");
  const infoKb = document.getElementById("info-kb");
  const infoVoice = document.getElementById("info-voice");
  const infoPersona = document.getElementById("info-persona");

  let lastWorld = null;
  let pendingPin = null;
  let inEditScene = false;
  let scanNoteTimer = null;
  let cachedApps = [];
  let cachedEntities = [];
  let voiceSyncEnabled = true;
  try { voiceSyncEnabled = localStorage.getItem("companion_voice_sync") !== "false"; } catch (_e) {}
  if (voiceSyncToggle) voiceSyncToggle.checked = voiceSyncEnabled;

  function setScanNote(msg, autoClearMs = 4000) {
    clearTimeout(scanNoteTimer);
    if (!worldScanNote) return;
    if (!msg) { worldScanNote.classList.add("hidden"); worldScanNote.textContent = ""; return; }
    worldScanNote.classList.remove("hidden");
    worldScanNote.textContent = msg;
    if (autoClearMs > 0) {
      scanNoteTimer = setTimeout(() => { worldScanNote.classList.add("hidden"); worldScanNote.textContent = ""; }, autoClearMs);
    }
  }

  function applyGlassSettings(raw, persist = true) {
    const next = {
      panelOpacity: clampNum(raw?.panelOpacity, 0, 85, GLASS_DEFAULTS.panelOpacity),
      glassBlur: clampNum(raw?.glassBlur, 0, 28, GLASS_DEFAULTS.glassBlur),
      bubbleOpacity: clampNum(raw?.bubbleOpacity, 20, 90, GLASS_DEFAULTS.bubbleOpacity),
      textOpacity: clampNum(raw?.textOpacity, 40, 100, GLASS_DEFAULTS.textOpacity),
    };
    const root = document.documentElement.style;
    root.setProperty("--glass-alpha", (next.panelOpacity / 100).toFixed(2));
    root.setProperty("--glass-blur", `${next.glassBlur}px`);
    root.setProperty("--bubble-alpha", (next.bubbleOpacity / 100).toFixed(2));
    root.setProperty("--text-alpha", (next.textOpacity / 100).toFixed(2));
    if (appShell) appShell.classList.toggle("low-panel-alpha", next.panelOpacity < 22);
    if (glassOpacityRange) glassOpacityRange.value = String(next.panelOpacity);
    if (glassOpacityVal) glassOpacityVal.textContent = `${next.panelOpacity}%`;
    if (glassBlurRange) glassBlurRange.value = String(next.glassBlur);
    if (glassBlurVal) glassBlurVal.textContent = `${next.glassBlur}px`;
    if (bubbleOpacityRange) bubbleOpacityRange.value = String(next.bubbleOpacity);
    if (bubbleOpacityVal) bubbleOpacityVal.textContent = `${next.bubbleOpacity}%`;
    if (textOpacityRange) textOpacityRange.value = String(next.textOpacity);
    if (textOpacityVal) textOpacityVal.textContent = `${next.textOpacity}%`;
    if (persist) { try { localStorage.setItem(GLASS_STORAGE_KEY, JSON.stringify(next)); } catch (_e) {} }
  }

  function loadGlassSettings() {
    try {
      const raw = localStorage.getItem(GLASS_STORAGE_KEY);
      if (raw) { applyGlassSettings(JSON.parse(raw), false); return; }
    } catch (_e) {}
    applyGlassSettings(GLASS_DEFAULTS, false);
  }

  function showWorldLevel(editMode) {
    inEditScene = Boolean(editMode);
    if (worldsLevelSwitch) worldsLevelSwitch.classList.toggle("hidden", inEditScene);
    if (worldsLevelEdit) worldsLevelEdit.classList.toggle("hidden", !inEditScene);
    if (presence?.setEditMode) presence.setEditMode(inEditScene);
  }

  function switchSubTab(name) {
    document.querySelectorAll("[data-settings-sub]").forEach((b) => b.classList.toggle("active", b.dataset.settingsSub === name));
    for (const sub of ["glass", "worlds", "assistant"]) {
      const pane = document.getElementById(`settings-${sub}`);
      if (pane) pane.classList.toggle("hidden", sub !== name);
    }
    if (name === "worlds") { showWorldLevel(false); loadWorld(); }
    else if (name === "assistant") { loadAssistantSettings(); loadApps(); loadEntities(); }
  }

  function renderEntitiesModal(payload) {
    if (Array.isArray(payload?.entities)) cachedEntities = payload.entities;
    const occs = payload?.occupants || lastWorld?.occupants || [];
    const speaker = payload?.active_speaker || lastWorld?.active_speaker || "aria";
    if (entitiesSummaryNames && cachedEntities.length) {
      entitiesSummaryNames.textContent = cachedEntities.map((e) => e.name).join(" · ");
    }
    if (!entitiesModalList) return;
    entitiesModalList.textContent = "";
    for (const ent of cachedEntities) {
      const row = document.createElement("div");
      row.className = "app-perm-row";
      const info = document.createElement("div");
      info.className = "app-perm-info";
      const nm = document.createElement("div");
      nm.className = "app-perm-name";
      nm.textContent = `${ent.name}${ent.id === speaker ? " (speaking)" : ""}`;
      const sub = document.createElement("div");
      sub.className = "app-perm-bin mono";
      sub.textContent = `${ent.kind} · ${ent.voice?.provider === "none" ? "silent" : (ent.voice?.voice_id || ent.voice?.provider || "voice")}`;
      info.append(nm, sub);

      const acts = document.createElement("div");
      acts.className = "settings-chips";
      const isVisitor = occs.some((o) => o.entity_id === ent.id && o.origin === "portal");
      const sw = document.createElement("button");
      sw.type = "button";
      sw.className = `hud-btn${ent.id === speaker ? " active" : ""}`;
      sw.textContent = "Switch";
      sw.addEventListener("click", () => summonEntity(ent.id, "switch"));
      acts.appendChild(sw);
      if (isVisitor) {
        const dis = document.createElement("button");
        dis.type = "button";
        dis.className = "hud-btn";
        dis.textContent = "Dismiss";
        dis.addEventListener("click", () => dismissEntity(ent.id));
        acts.appendChild(dis);
      } else {
        const prt = document.createElement("button");
        prt.type = "button";
        prt.className = "hud-btn";
        prt.textContent = "Portal";
        prt.addEventListener("click", () => summonEntity(ent.id, "portal"));
        acts.appendChild(prt);
      }
      row.append(info, acts);
      entitiesModalList.appendChild(row);
    }
  }

  async function loadEntities() {
    try {
      const res = await fetch("/api/entities", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      renderEntitiesModal(data);
    } catch (_e) {}
  }

  async function summonEntity(entityId, mode = "switch") {
    const data = await postWorld("/api/entities/summon", { entity_id: entityId, mode });
    if (data) renderEntitiesModal(data);
  }

  async function dismissEntity(entityId) {
    const data = await postWorld("/api/entities/dismiss", { entity_id: entityId });
    if (data) renderEntitiesModal(data);
  }

  function openEntitiesModal() {
    if (entitiesModalBackdrop) entitiesModalBackdrop.classList.remove("hidden");
    loadEntities();
  }

  function closeEntitiesModal() {
    if (entitiesModalBackdrop) entitiesModalBackdrop.classList.add("hidden");
  }

  function syncStageMode(mode) {
    const clean = String(mode || "portrait").toLowerCase() === "world" ? "world" : "portrait";
    document.querySelectorAll("[data-stage-mode]").forEach((b) => b.classList.toggle("active", b.dataset.stageMode === clean));
    if (worldsControlsWrap) worldsControlsWrap.classList.toggle("hidden", clean !== "world");
    if (clean === "portrait" && inEditScene) showWorldLevel(false);
    if (presence?.setStageMode) presence.setStageMode(clean);
  }

  async function setStageMode(mode) {
    const clean = String(mode || "portrait").toLowerCase() === "world" ? "world" : "portrait";
    syncStageMode(clean);
    try {
      const res = await fetch("/api/settings", { method: "POST", headers: headers(), body: JSON.stringify({ ui: { stage_mode: clean } }) });
      if (res.ok) {
        const d = await res.json();
        if (d.world) { renderWorld(d.world); if (onWorldChange) onWorldChange(d.world); }
      }
    } catch (_e) {}
  }

  function renderWorld(payload) {
    const prevPlace = lastWorld?.life?.place_id;
    lastWorld = payload;
    if (payload?.stage_mode === "portrait" || payload?.stage_mode === "world") syncStageMode(payload.stage_mode);
    const life = payload?.life || {};
    if (prevPlace && life.place_id && prevPlace !== life.place_id) setScanNote("", 0);
    const places = payload?.places || [];
    const mode = payload?.mode || life.mode || "auto";
    if (worldAutoToggle) worldAutoToggle.checked = mode === "auto";
    if (worldFoldersOnlyToggle) worldFoldersOnlyToggle.checked = Boolean(payload?.folders_only);
    const showRestore = (payload?.hidden_places || []).length > 0 && !payload?.folders_only;
    if (worldRestoreBtn) worldRestoreBtn.classList.toggle("hidden", !showRestore);
    if (worldHideBtn) worldHideBtn.classList.toggle("hidden", places.length <= 1);
    if (worldPlacesGrid) {
      worldPlacesGrid.textContent = "";
      for (const p of places) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `hud-btn${p.id === life.place_id && mode === "manual" ? " active" : p.id === life.place_id ? " soft-active" : ""}`;
        btn.textContent = p.label;
        btn.addEventListener("click", () => selectPlace(p.id));
        worldPlacesGrid.appendChild(btn);
      }
    }
    const active = places.find((p) => p.id === life.place_id) || places[0];
    if (active) {
      const hasGlb = Boolean(active.has_glb || active.render_mode === "3d_glb");
      const isModeB = hasGlb || active.render_mode === "3d_starter";
      if (world3dRow) world3dRow.classList.toggle("hidden", hasGlb);
      if (worldGlbBadge) worldGlbBadge.classList.toggle("hidden", !hasGlb);
      if (world3dToggle) world3dToggle.checked = active.render_mode === "3d_starter";
      if (world3dCalib) world3dCalib.classList.toggle("hidden", !isModeB);
      const fOff = Number(active.view_3d?.floor_offset ?? 0) || 0;
      if (worldFloorRange) worldFloorRange.value = String(fOff);
      if (worldFloorVal) worldFloorVal.textContent = fOff.toFixed(2);
      if (presence?.setEditMode) presence.setEditMode(inEditScene && isModeB);
    }
    if (worldEditTitle) worldEditTitle.textContent = active ? `Edit ${active.label}` : "Edit Scene";
    if (worldDesc) worldDesc.textContent = active ? (active.description || active.ambient_mood || "") : "";
    if (worldAnchorsGrid) {
      worldAnchorsGrid.textContent = "";
      for (const a of active?.anchors || []) {
        const wrap = document.createElement("span");
        wrap.className = "anchor-chip-wrap";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `hud-btn${a.id === life.anchor_id ? " active" : ""}`;
        btn.textContent = a.label;
        btn.title = a.activity || a.label;
        btn.addEventListener("click", () => interactAnchor(a.id));
        const del = document.createElement("button");
        del.type = "button";
        del.className = "item-del-btn anchor-chip-del";
        del.title = `Remove ${a.label}`;
        del.setAttribute("aria-label", `Remove ${a.label}`);
        del.textContent = "×";
        del.addEventListener("click", () => deleteAnchor(active.id, a.id));
        wrap.append(btn, del);
        worldAnchorsGrid.appendChild(wrap);
      }
    }
  }

  function renderAppsSummary(apps) {
    if (!appsSummaryCounts) return;
    let auto = 0, ask = 0, off = 0;
    for (const a of apps) {
      if (a.permission === "auto") auto += 1;
      else if (a.permission === "off") off += 1;
      else ask += 1;
    }
    appsSummaryCounts.textContent = `${auto} Auto · ${ask} Ask · ${off} Off`;
  }

  function renderAppsList() {
    if (!appsModalList) return;
    const q = (appsSearchInput?.value || "").trim().toLowerCase();
    const filtered = cachedApps.filter((a) => !q || a.label.toLowerCase().includes(q) || a.id.toLowerCase().includes(q) || (a.candidates || []).some((c) => c.toLowerCase().includes(q)));
    appsModalList.textContent = "";
    if (!filtered.length) {
      const empty = document.createElement("div");
      empty.className = "empty-note";
      empty.textContent = "No matching apps.";
      appsModalList.appendChild(empty);
      return;
    }
    for (const app of filtered) {
      const row = document.createElement("div");
      row.className = "app-perm-row";
      const info = document.createElement("div");
      info.className = "app-perm-info";
      const name = document.createElement("div");
      name.className = "app-perm-name";
      name.textContent = app.label;
      const bin = document.createElement("div");
      bin.className = "app-perm-bin mono";
      bin.textContent = app.installed ? (app.resolved_binary || "").split("/").pop() : `not installed (${(app.candidates || []).join(", ")})`;
      info.append(name, bin);

      const seg = document.createElement("div");
      seg.className = "pill-group";
      for (const mode of ["auto", "ask", "off"]) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = `mini-seg${app.permission === mode ? " active" : ""}`;
        b.textContent = mode.charAt(0).toUpperCase() + mode.slice(1);
        b.addEventListener("click", () => updateAppPermission(app.id, mode));
        seg.appendChild(b);
      }
      row.append(info, seg);
      appsModalList.appendChild(row);
    }
  }

  async function loadApps() {
    try {
      const res = await fetch("/api/apps", { cache: "no-store" });
      if (!res.ok) return;
      cachedApps = (await res.json()).apps || [];
      renderAppsSummary(cachedApps);
      renderAppsList();
    } catch (_e) {}
  }

  async function updateAppPermission(appId, permission) {
    try {
      const res = await fetch("/api/apps/permission", { method: "POST", headers: headers(), body: JSON.stringify({ app: appId, permission }) });
      if (!res.ok) return;
      cachedApps = (await res.json()).apps || [];
      renderAppsSummary(cachedApps);
      renderAppsList();
    } catch (_e) {}
  }

  function openAppsModal() {
    if (appsModalBackdrop) appsModalBackdrop.classList.remove("hidden");
    if (appsAddError) appsAddError.classList.add("hidden");
    loadApps();
    if (appsSearchInput) { appsSearchInput.value = ""; appsSearchInput.focus(); }
  }

  function closeAppsModal() {
    if (appsModalBackdrop) appsModalBackdrop.classList.add("hidden");
  }

  function exitPinMode() {
    pendingPin = null;
    if (presence) presence.setPinMode(false);
    if (pinHint) pinHint.classList.add("hidden");
    if (pinForm) pinForm.classList.add("hidden");
    if (worldPinBtn) worldPinBtn.classList.remove("active");
  }

  function enterPinMode() {
    if (!presence) return;
    if (pinForm) pinForm.classList.add("hidden");
    if (pinHint) pinHint.classList.remove("hidden");
    if (worldPinBtn) worldPinBtn.classList.add("active");
    presence.setPinMode(true, (x, y, cx, cy, hit3d = null) => {
      pendingPin = {
        place: lastWorld?.life?.place_id || "home", x, y,
        pos: Array.isArray(hit3d?.pos) ? hit3d.pos : null,
        yaw: typeof hit3d?.yaw === "number" ? hit3d.yaw : 0,
      };
      if (pinHint) pinHint.classList.add("hidden");
      if (pinForm) {
        pinForm.style.left = `${Math.max(16, Math.min(window.innerWidth - 270, cx + 10))}px`;
        pinForm.style.top = `${Math.max(16, Math.min(window.innerHeight - 190, cy + 10))}px`;
        pinForm.classList.remove("hidden");
      }
      if (pinLabelInput) { pinLabelInput.value = ""; pinLabelInput.focus(); }
      if (pinActivityInput) pinActivityInput.value = "";
    });
  }

  async function postWorld(url, body, method = "POST") {
    try {
      const opts = { method, headers: headers() };
      if (body !== undefined) opts.body = JSON.stringify(body);
      const res = await fetch(url, opts);
      if (!res.ok) return null;
      const data = await res.json();
      renderWorld(data);
      if (onWorldChange) onWorldChange(data);
      return data;
    } catch (_e) { return null; }
  }

  const selectPlace = (placeId, anchorId = null) => postWorld("/api/world/place", anchorId ? { place: placeId, anchor: anchorId } : { place: placeId });
  const interactAnchor = (anchorId) => postWorld("/api/world/interact", { anchor: anchorId });
  const hidePlace = (placeId) => postWorld("/api/world/hide", { place: placeId });
  const restorePlaces = () => postWorld("/api/world/restore", {});
  const deleteAnchor = (placeId, anchorId) => postWorld(`/api/world/anchors/${encodeURIComponent(placeId)}/${encodeURIComponent(anchorId)}`, undefined, "DELETE");

  async function loadWorld() {
    try {
      const res = await fetch("/api/world", { cache: "no-store" });
      if (!res.ok) return null;
      const data = await res.json();
      renderWorld(data);
      if (onWorldChange) onWorldChange(data);
      return data;
    } catch (_e) { return null; }
  }

  async function scanCurrentPlace() {
    const pid = lastWorld?.life?.place_id || "home";
    if (worldScanBtn) { worldScanBtn.disabled = true; worldScanBtn.textContent = "Scanning..."; }
    setScanNote(`Scanning ${pid}...`, 0);
    try {
      const res = await fetch("/api/world/scan", { method: "POST", headers: headers(), body: JSON.stringify({ place: pid, force: true }) });
      const data = await res.json().catch(() => ({ ok: false }));
      if (data.places) { renderWorld(data); if (onWorldChange) onWorldChange(data); }
      setScanNote(data.ok ? `Found ${(data.scan?.scene?.anchors || []).length} object(s).` : (data.scan?.message || data.error || "Couldn't scan this scene right now."), 4000);
    } catch (_e) {
      setScanNote("Couldn't scan this scene right now.", 4000);
    } finally {
      if (worldScanBtn) { worldScanBtn.disabled = false; worldScanBtn.textContent = "Auto-Detect"; }
    }
  }

  async function loadAssistantSettings() {
    try {
      const res = await fetch("/api/settings", { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      if (infoModel) infoModel.textContent = data.info?.model || "—";
      if (infoKb) infoKb.textContent = `KB ${data.info?.kb_count ?? 0}`;
      if (infoVoice) {
        const rate = data.info?.voice_rate ? ` · ${data.info.voice_rate}` : "";
        infoVoice.textContent = `${data.info?.voice_provider || "—"} (${data.info?.voice_model || "—"})${rate}`;
      }
      if (infoPersona) infoPersona.textContent = data.info?.persona_name || "Aria";
      if (thinkingFillersToggle && typeof data.voice?.thinking_fillers === "boolean") {
        thinkingFillersToggle.checked = data.voice.thinking_fillers;
      }
    } catch (_e) {}
  }

  function syncThemeButtons(theme) {
    document.querySelectorAll("[data-theme-btn]").forEach((b) => b.classList.toggle("active", b.dataset.themeBtn === theme));
  }

  function bind() {
    document.querySelectorAll("[data-settings-sub]").forEach((b) => b.addEventListener("click", () => switchSubTab(b.dataset.settingsSub)));
    document.querySelectorAll("[data-theme-btn]").forEach((b) => b.addEventListener("click", () => applyTheme(b.dataset.themeBtn)));
    document.querySelectorAll("[data-stage-mode]").forEach((b) => b.addEventListener("click", () => setStageMode(b.dataset.stageMode)));
    const onInput = () => applyGlassSettings({ panelOpacity: glassOpacityRange?.value, glassBlur: glassBlurRange?.value, bubbleOpacity: bubbleOpacityRange?.value, textOpacity: textOpacityRange?.value }, true);
    for (const el of [glassOpacityRange, glassBlurRange, bubbleOpacityRange, textOpacityRange]) if (el) el.addEventListener("input", onInput);
    if (glassResetBtn) glassResetBtn.addEventListener("click", () => applyGlassSettings(GLASS_DEFAULTS, true));

    if (worldEditOpen) worldEditOpen.addEventListener("click", () => showWorldLevel(true));
    if (worldEditBack) worldEditBack.addEventListener("click", () => { exitPinMode(); showWorldLevel(false); });
    if (worldAutoToggle) worldAutoToggle.addEventListener("change", () => worldAutoToggle.checked ? selectPlace("auto") : (lastWorld?.life?.place_id && selectPlace(lastWorld.life.place_id, lastWorld.life.anchor_id)));
    if (world3dToggle) world3dToggle.addEventListener("change", () => {
      const pid = lastWorld?.life?.place_id || "home";
      postWorld("/api/worlds/mode", { place: pid, render_mode: world3dToggle.checked ? "3d_starter" : "2d" });
    });
    if (worldFoldersOnlyToggle) worldFoldersOnlyToggle.addEventListener("change", async () => {
      try {
        const res = await fetch("/api/settings", { method: "POST", headers: headers(), body: JSON.stringify({ life: { folders_only: worldFoldersOnlyToggle.checked } }) });
        if (res.ok) { const d = await res.json(); if (d.world) { renderWorld(d.world); if (onWorldChange) onWorldChange(d.world); } }
      } catch (_e) {}
    });
    if (worldHideBtn) worldHideBtn.addEventListener("click", () => { if (lastWorld?.life?.place_id) { hidePlace(lastWorld.life.place_id); showWorldLevel(false); } });
    if (worldRestoreBtn) worldRestoreBtn.addEventListener("click", restorePlaces);
    if (worldScanBtn) worldScanBtn.addEventListener("click", scanCurrentPlace);
    if (worldPinBtn) worldPinBtn.addEventListener("click", enterPinMode);
    if (worldFloorRange) worldFloorRange.addEventListener("input", () => {
      const val = Number(worldFloorRange.value) || 0;
      if (worldFloorVal) worldFloorVal.textContent = val.toFixed(2);
      if (presence?.setFloorOffset) presence.setFloorOffset(val);
    });
    if (worldView3dSave) worldView3dSave.addEventListener("click", async () => {
      const pid = lastWorld?.life?.place_id || "home";
      const st = presence?.getView3dState ? presence.getView3dState() : null;
      if (!st) return;
      const data = await postWorld("/api/worlds/view3d", { place: pid, ...st });
      setScanNote(data?.ok ? "3D view saved." : "Couldn't save 3D view.", 2500);
    });
    if (worldView3dReset) worldView3dReset.addEventListener("click", async () => {
      const pid = lastWorld?.life?.place_id || "home";
      if (presence?.resetView3d) presence.resetView3d();
      const data = await postWorld("/api/worlds/view3d", { place: pid, reset: true });
      setScanNote(data?.ok ? "3D view reset." : "Couldn't reset 3D view.", 2500);
    });
    if (pinHintCancel) pinHintCancel.addEventListener("click", exitPinMode);
    if (pinCancelBtn) pinCancelBtn.addEventListener("click", exitPinMode);
    if (pinForm) pinForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (!pendingPin) return;
      const label = (pinLabelInput?.value || "").trim();
      if (!label) return;
      const body = { place: pendingPin.place, label, x: pendingPin.x, y: pendingPin.y, activity: (pinActivityInput?.value || "").trim() };
      if (pendingPin.pos) { body.pos = pendingPin.pos; body.yaw = pendingPin.yaw || 0; }
      try { await postWorld("/api/world/anchors", body); }
      finally { exitPinMode(); }
    });

    if (appsManageBtn) appsManageBtn.addEventListener("click", openAppsModal);
    if (entitiesManageBtn) entitiesManageBtn.addEventListener("click", openEntitiesModal);
    if (entitiesModalClose) entitiesModalClose.addEventListener("click", closeEntitiesModal);
    if (entitiesModalBackdrop) entitiesModalBackdrop.addEventListener("click", (ev) => { if (ev.target === entitiesModalBackdrop) closeEntitiesModal(); });
    if (voiceSyncToggle) voiceSyncToggle.addEventListener("change", () => {
      voiceSyncEnabled = Boolean(voiceSyncToggle.checked);
      try { localStorage.setItem("companion_voice_sync", String(voiceSyncEnabled)); } catch (_e) {}
    });
    if (thinkingFillersToggle) thinkingFillersToggle.addEventListener("change", async () => {
      try {
        await fetch("/api/settings", {
          method: "POST",
          headers: headers(),
          body: JSON.stringify({ voice: { thinking_fillers: Boolean(thinkingFillersToggle.checked) } }),
        });
      } catch (_e) {}
    });
    if (appsModalClose) appsModalClose.addEventListener("click", closeAppsModal);
    if (appsModalBackdrop) appsModalBackdrop.addEventListener("click", (ev) => { if (ev.target === appsModalBackdrop) closeAppsModal(); });
    if (appsSearchInput) appsSearchInput.addEventListener("input", renderAppsList);
    if (appsAddForm) appsAddForm.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (appsAddError) appsAddError.classList.add("hidden");
      try {
        const res = await fetch("/api/apps/add", { method: "POST", headers: headers(), body: JSON.stringify({ app: appsAddName?.value || "", binary: appsAddBin?.value || "", permission: appsAddPerm?.value || "ask" }) });
        const data = await res.json().catch(() => ({ ok: false, error: "Could not add app." }));
        if (!res.ok || !data.ok) {
          if (appsAddError) { appsAddError.textContent = data.error || "Invalid app."; appsAddError.classList.remove("hidden"); }
          return;
        }
        cachedApps = data.apps || [];
        renderAppsSummary(cachedApps);
        renderAppsList();
        if (appsAddName) appsAddName.value = "";
        if (appsAddBin) appsAddBin.value = "";
      } catch (_e) {}
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (entitiesModalBackdrop && !entitiesModalBackdrop.classList.contains("hidden")) closeEntitiesModal();
        else if (appsModalBackdrop && !appsModalBackdrop.classList.contains("hidden")) closeAppsModal();
        else if (pendingPin || (pinHint && !pinHint.classList.contains("hidden"))) exitPinMode();
      }
    });
  }

  return {
    bind, loadGlassSettings, switchSubTab, loadWorld, renderWorld, interactAnchor,
    loadAssistantSettings, loadApps, loadEntities, summonEntity, dismissEntity,
    syncThemeButtons, syncStageMode, isVoiceSyncEnabled: () => voiceSyncEnabled,
  };
}
