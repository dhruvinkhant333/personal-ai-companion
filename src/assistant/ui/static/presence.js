// Full-viewport 2.5D multi-world depth stage (ready for Milestone 11 VRM upgrade).
// Exposes window.AriaPresence: init/setLife/setWorld/onInteract/setState/setTheme/setAudioLevel/setCustomScenes/destroy.

const SLOTS = {
  early_morning: { skyA: "#f6bd92", skyB: "#4e6fa8", wallA: "#221d2b", wallB: "#15121d", ray: "rgba(255,198,142,0.14)", sill: "#1f181c", lamp: "rgba(255,192,126,0.28)", orb: "#f6bd92", stars: 0.25, sun: true },
  morning:       { skyA: "#d8edff", skyB: "#5a9bd8", wallA: "#1e293b", wallB: "#131b29", ray: "rgba(218,240,255,0.15)", sill: "#1a202a", lamp: "rgba(180,220,255,0.12)", orb: "#7dd3fc", stars: 0.0,  sun: true },
  afternoon:     { skyA: "#ffe8c2", skyB: "#4c8ec9", wallA: "#222836", wallB: "#161b25", ray: "rgba(255,232,188,0.14)", sill: "#1e1d23", lamp: "rgba(255,214,150,0.14)", orb: "#93c5fd", stars: 0.0,  sun: true },
  evening:       { skyA: "#f29b64", skyB: "#3d3f74", wallA: "#271b26", wallB: "#15101a", ray: "rgba(244,156,96,0.16)",  sill: "#22171d", lamp: "rgba(251,188,108,0.34)", orb: "#f5b07a", stars: 0.22, sun: true },
  night:         { skyA: "#1e3a6e", skyB: "#091020", wallA: "#121826", wallB: "#090d16", ray: "rgba(130,175,245,0.09)", sill: "#12151e", lamp: "rgba(245,185,95,0.38)",  orb: "#67b7d1", stars: 0.82, sun: false },
  late_night:    { skyA: "#112242", skyB: "#050811", wallA: "#0e121c", wallB: "#070a11", ray: "rgba(96,148,216,0.06)",  sill: "#0c0f16", lamp: "rgba(235,168,85,0.26)",  orb: "#5ea1bd", stars: 0.94, sun: false },
};
const STARS = Array.from({ length: 48 }, (_, i) => ({ x: ((i * 73.1) % 100) / 100, y: ((i * 41.7) % 62) / 100, r: 0.75 + (i % 3) * 0.5, p: i * 1.3 }));
const CLOUDS = Array.from({ length: 5 }, (_, i) => ({ x: i * 0.24, y: 0.16 + (i % 3) * 0.11, w: 0.14 + (i % 3) * 0.04, s: 0.0028 + (i % 2) * 0.0014 }));
const MOTES = Array.from({ length: 24 }, (_, i) => ({ x: ((i * 37.9) % 100) / 100, y: ((i * 61.3) % 78) / 100, r: 0.9 + (i % 3) * 0.65, vx: 0.004 + (i % 4) * 0.002, p: i * 0.9 }));
const EXTS = [".webp", ".png", ".jpg", ".jpeg"];

function findFlatAsset(files, bases) {
  const lower = new Map(files.map((f) => [f.toLowerCase(), f]));
  for (const base of bases) {
    for (const ext of EXTS) {
      const hit = lower.get(`${base.toLowerCase()}${ext}`);
      if (hit) return `/api/scenes/${encodeURIComponent(hit)}`;
    }
  }
  return null;
}

function findUrlByStem(urls, stems) {
  const map = new Map();
  for (const u of urls || []) {
    const file = decodeURIComponent(u.split("/").pop() || "").toLowerCase();
    const dot = file.lastIndexOf(".");
    if (dot > 0) map.set(file.slice(0, dot), u);
  }
  for (const s of stems) {
    const hit = map.get(s.toLowerCase());
    if (hit) return hit;
  }
  return null;
}

class PresenceController {
  constructor() {
    this._root = this._canvas = this._ctx = this._bgImg = this._vrmCanvas = this._vrm = this._fgImg = this._spriteWrap = this._spriteImg = this._markers = this._raf = this._ro = null;
    this._t = this._lastTs = this._audio = 0;
    this._vrmReady = false;
    this._vrmInitStarted = false;
    this._expr = { name: "soft_smile", blend: null };
    this._w = this._h = 1;
    this._life = { time_slot: "night", scene_id: "cozy_lamp", place_id: "home", anchor_id: "desk", anchor_x: 0.30, anchor_y: 0.72, anchor_scale: 1.0, posture: "seated_alert" };
    this._places = [];
    this._state = "IDLE";
    this._theme = "midnight";
    this._stageMode = "portrait";
    this._scenes = [];
    this._hasBg = false;
    this._interactCb = null;
    this._pinMode = false;
    this._pinCb = null;
    this._ax = 0.30;
    this._ay = 0.72;
    this._asc = 1.0;
    this._onResize = () => this._resize();
    this._onVis = () => this._syncLoop();
    this._onStageClick = (ev) => {
      if (!this._pinMode || !this._pinCb || !this._root) return;
      if (ev.target && ev.target.closest && ev.target.closest(".anchor-dot")) return;
      const rect = this._root.getBoundingClientRect();
      const x = Math.max(0.05, Math.min(0.95, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const y = Math.max(0.05, Math.min(0.95, (ev.clientY - rect.top) / Math.max(1, rect.height)));
      const hit3d = (this._isModeB() && this._vrm?.pickWorldPoint) ? this._vrm.pickWorldPoint(ev.clientX, ev.clientY) : null;
      this._pinCb(Number(x.toFixed(3)), Number(y.toFixed(3)), ev.clientX, ev.clientY, hit3d);
    };
    this._pinEls = new Map();
  }

  init(containerEl) {
    if (!containerEl) return this;
    this.destroy();
    this._root = containerEl;
    containerEl.dataset.stageMode = this._stageMode;
    containerEl.textContent = "";
    this._canvas = document.createElement("canvas");
    this._canvas.className = "room-canvas";
    this._ctx = this._canvas.getContext("2d");
    this._bgImg = document.createElement("img");
    this._bgImg.className = "room-bg-img hidden";
    this._bgImg.alt = "";
    this._vrmCanvas = document.createElement("canvas");
    this._vrmCanvas.className = "aria-vrm-canvas hidden";
    this._spriteWrap = document.createElement("div");
    this._spriteWrap.className = "aria-sprite-wrap hidden";
    this._spriteImg = document.createElement("img");
    this._spriteImg.className = "aria-sprite-img";
    this._spriteImg.alt = "Aria";
    this._spriteWrap.appendChild(this._spriteImg);
    this._fgImg = document.createElement("img");
    this._fgImg.className = "room-fg-img hidden";
    this._fgImg.alt = "";
    this._occLayer = document.createElement("div");
    this._occLayer.className = "occupant-layer";
    this._markers = document.createElement("div");
    this._markers.className = "anchor-markers";
    const vignette = document.createElement("div");
    vignette.className = "room-vignette";
    containerEl.append(this._canvas, this._bgImg, this._vrmCanvas, this._spriteWrap, this._fgImg, this._occLayer, this._markers, vignette);
    this._resize();
    if (typeof ResizeObserver !== "undefined") { this._ro = new ResizeObserver(this._onResize); this._ro.observe(containerEl); }
    window.addEventListener("resize", this._onResize);
    document.addEventListener("visibilitychange", this._onVis);
    containerEl.addEventListener("click", this._onStageClick);
    this._applyAssets();
    this._renderMarkers();
    this._syncLoop();
    this._tryInitVrm();
    return this;
  }

  async _tryInitVrm() {
    if (this._vrmInitStarted || !this._vrmCanvas) return;
    this._vrmInitStarted = true;
    window.__ariaVrmStatus = "loading";
    try {
      const checks = await Promise.all([
        fetch("/static/vendor/three-vrm.module.min.js", { method: "HEAD", cache: "no-store" }),
        fetch("/static/vendor/GLTFLoader.js", { method: "HEAD", cache: "no-store" }),
        fetch("/static/vendor/BufferGeometryUtils.js", { method: "HEAD", cache: "no-store" }),
        fetch("/api/entities/aria/avatar", { method: "HEAD", cache: "no-store" }),
      ]);
      const names = ["three-vrm.module.min.js", "GLTFLoader.js", "BufferGeometryUtils.js", "avatar.vrm"];
      const missing = names.filter((_n, i) => !checks[i].ok);
      if (missing.length) {
        const msg = `missing assets: ${missing.join(", ")}`;
        window.__ariaVrmStatus = `error: ${msg}`;
        console.warn("[VRM]", msg);
        return;
      }
      const avType = (checks[3].headers.get("content-type") || "").toLowerCase();
      if (!avType.includes("gltf") && !avType.includes("octet-stream")) {
        const msg = `avatar is not VRM (${avType || "unknown content-type"})`;
        window.__ariaVrmStatus = `error: ${msg}`;
        console.warn("[VRM]", msg);
        return;
      }
      console.info("[VRM] Loading MToon cel-shaded stage...");
      const mod = await import("/static/vrm_stage.js");
      if (!this._vrmCanvas) return;
      const stage = new mod.VRMStage(this._vrmCanvas, {
        vrmUrl: "/api/entities/aria/avatar",
        exprUrl: "/api/entities/aria/expressions",
      });
      const ok = await stage.init();
      if (!ok || !this._vrmCanvas) {
        stage.destroy();
        window.__ariaVrmStatus = "error: stage init returned false";
        console.warn("[VRM] Stage init aborted.");
        return;
      }
      this._vrm = stage;
      this._vrmReady = true;
      if (typeof this._vrm.setStageMode === "function") this._vrm.setStageMode(this._stageMode);
      if (typeof this._vrm.setOnProjectedPins === "function") {
        this._vrm.setOnProjectedPins((items) => this._applyProjectedPins(items));
      }
      this._vrmCanvas.classList.remove("hidden");
      this._vrm.setState(this._state);
      this._vrm.setLife(this._life);
      if (this._expr?.name) this._vrm.setExpression(this._expr.name, this._expr.blend);
      this._applyAssets();
      this._renderMarkers();
      this._renderOccupants();
      window.__ariaVrmStatus = "ready";
      console.info("[VRM] Ready.");
    } catch (err) {
      const reason = err?.message || String(err);
      window.__ariaVrmStatus = `error: ${reason}`;
      console.error("[VRM] Failed to initialize 3D stage:", err);
    }
  }

  onInteract(cb) { this._interactCb = typeof cb === "function" ? cb : null; }
  setPinMode(on, onPick = null) {
    this._pinMode = Boolean(on);
    this._pinCb = this._pinMode && typeof onPick === "function" ? onPick : null;
    if (this._root) this._root.classList.toggle("pin-mode", this._pinMode);
    if (this._vrm?.setPinActive) this._vrm.setPinActive(this._pinMode);
    if (this._pinMode && this._vrm?.setEditMode) this._vrm.setEditMode(false);
  }
  setEditMode(on) {
    const active = Boolean(on) && this._isModeB();
    if (this._root) this._root.classList.toggle("edit-mode", active);
    if (this._vrm?.setEditMode) this._vrm.setEditMode(active);
  }
  setFloorOffset(val) { if (this._vrm?.setFloorOffset) this._vrm.setFloorOffset(val); }
  getView3dState() { return this._vrm?.getView3dState ? this._vrm.getView3dState() : null; }
  resetView3d() { return this._vrm?.resetView3d ? this._vrm.resetView3d() : null; }
  isModeB() { return this._isModeB(); }
  isPortrait() { return this._stageMode === "portrait"; }
  getStageMode() { return this._stageMode; }
  setStageMode(mode) {
    const clean = String(mode || "portrait").toLowerCase() === "world" ? "world" : "portrait";
    this._stageMode = clean;
    if (this._root) this._root.dataset.stageMode = clean;
    if (this._vrm && typeof this._vrm.setStageMode === "function") this._vrm.setStageMode(clean);
    this._applyAssets();
    this._renderOccupants();
    this._renderMarkers();
  }
  setLife(snap) {
    if (snap && typeof snap === "object") {
      this._life = { ...this._life, ...snap };
      if (this._vrm) this._vrm.setLife(this._life);
      this._applyAssets();
      this._renderMarkers();
    }
  }
  setWorld(payload) {
    if (!payload || typeof payload !== "object") return;
    if (payload.stage_mode === "portrait" || payload.stage_mode === "world") {
      this._stageMode = payload.stage_mode;
      if (this._root) this._root.dataset.stageMode = this._stageMode;
      if (this._vrm && typeof this._vrm.setStageMode === "function") this._vrm.setStageMode(this._stageMode);
    }
    if (Array.isArray(payload.places)) this._places = payload.places;
    if (payload.life && typeof payload.life === "object") this._life = { ...this._life, ...payload.life };
    if (Array.isArray(payload.occupants)) this._occupants = payload.occupants;
    if (this._vrm) this._vrm.setLife(this._life);
    this._applyAssets();
    this._renderOccupants();
    this._renderMarkers();
    if (payload.portal_fx) this._spawnPortalFx(payload.portal_fx);
  }

  _spawnPortalFx(fx) {
    if (!this._root || !fx) return;
    const place = this._activePlace();
    const anchor = (place?.anchors || []).find((a) => a.id === fx.anchor_id);
    const x = Number(anchor?.x ?? this._life.anchor_x ?? 0.35);
    const y = Number(anchor?.y ?? this._life.anchor_y ?? 0.65);
    const ring = document.createElement("div");
    ring.className = "portal-ring";
    ring.dataset.fx = fx.type === "out" ? "out" : "in";
    ring.style.left = `${(x * 100).toFixed(1)}%`;
    ring.style.top = `${(y * 100).toFixed(1)}%`;
    this._root.appendChild(ring);
    setTimeout(() => ring.remove(), 900);
  }

  _renderOccupants() {
    if (!this._occLayer) return;
    if (this._stageMode === "portrait") { this._occLayer.textContent = ""; return; }
    const occs = Array.isArray(this._occupants) ? this._occupants : [];
    this._occLayer.textContent = "";
    for (const o of occs) {
      if (o.origin === "native" && ((this._vrmReady) || (this._spriteWrap && !this._spriteWrap.classList.contains("hidden")))) continue;
      const badge = document.createElement("div");
      badge.className = "occupant-badge";
      badge.style.left = `${(Number(o.x ?? 0.31) * 100).toFixed(1)}%`;
      badge.style.top = `${(Math.max(0.18, Number(o.y ?? 0.72) - 0.04) * 100).toFixed(1)}%`;
      if (o.avatar_url) {
        const img = document.createElement("img");
        img.className = "occupant-avatar";
        img.src = o.avatar_url;
        img.alt = o.name;
        badge.appendChild(img);
      } else {
        const aura = document.createElement("div");
        aura.className = "occupant-aura";
        aura.dataset.accent = o.accent || "amber";
        aura.textContent = o.kind === "pet" ? "✦" : String(o.name || "?").charAt(0).toUpperCase();
        badge.appendChild(aura);
      }
      const nm = document.createElement("span");
      nm.className = "occupant-name";
      nm.textContent = o.origin === "portal" ? `${o.name} · portal` : o.name;
      badge.appendChild(nm);
      this._occLayer.appendChild(badge);
    }
  }
  setState(next) {
    this._state = String(next || "IDLE").toUpperCase();
    if (this._root) this._root.dataset.state = this._state;
    if (this._vrm) this._vrm.setState(this._state);
    this._applyAssets();
  }
  setTheme(next) { this._theme = next === "warm" ? "warm" : "midnight"; }
  setAudioLevel(level) {
    this._audio = Math.max(0, Math.min(1, Number(level) || 0));
    if (this._vrm) this._vrm.setAudioLevel(this._audio);
  }
  setExpression(name, blend = null, opts = {}) {
    this._expr = { name: String(name || "neutral"), blend };
    if (this._vrm) this._vrm.setExpression(this._expr.name, blend, opts);
  }
  triggerGreeting() {
    if (this._vrm && typeof this._vrm.triggerGreeting === "function") this._vrm.triggerGreeting();
  }
  triggerReaction(durationMs = 3000) {
    if (this._vrm && typeof this._vrm.triggerReaction === "function") this._vrm.triggerReaction(durationMs);
  }
  setViewMode(mode, opts = {}) {
    const clean = String(mode || "room").toLowerCase() === "closeup" ? "closeup" : "room";
    if (this._root) this._root.dataset.view = clean;
    if (this._vrm && typeof this._vrm.setViewMode === "function") this._vrm.setViewMode(clean, opts);
  }
  toggleViewMode() {
    const next = (this._vrm && typeof this._vrm.toggleViewMode === "function") ? this._vrm.toggleViewMode() : "room";
    if (this._root) this._root.dataset.view = next;
    return next;
  }
  setCustomScenes(files) { this._scenes = Array.isArray(files) ? files.filter((s) => typeof s === "string") : []; this._applyAssets(); }
  _swapImg(img, url) { if (url && img.dataset.src !== url) { img.src = url; img.dataset.src = url; } }

  _activePlace() {
    const pid = this._life.place_id || "home";
    return this._places.find((p) => p.id === pid) || null;
  }

  _isModeB() {
    if (this._stageMode === "portrait") return false;
    const place = this._activePlace();
    const mode = String(this._life.render_mode || place?.render_mode || "2d").toLowerCase();
    return Boolean(this._vrmReady) && (mode === "3d_starter" || mode === "3d_glb");
  }

  _applyAssets() {
    if (!this._bgImg || !this._fgImg || !this._spriteWrap || !this._spriteImg) return;
    const place = this._activePlace();
    const pid = this._life.place_id || "home";
    const portrait = this._stageMode === "portrait";
    const modeB = this._isModeB();
    if (this._root) {
      this._root.dataset.stageMode = this._stageMode;
      this._root.dataset.renderMode = portrait ? "portrait" : (modeB ? String(this._life.render_mode || place?.render_mode || "3d_starter") : "2d");
    }
    let bg = this._life.bg_url || place?.bg_url || null;
    if (!bg && pid === "home") bg = findFlatAsset(this._scenes, [this._life.scene_id || "", this._life.time_slot || "", "room"]);
    this._hasBg = Boolean(bg) && !modeB && !portrait;
    if (!modeB && !portrait) this._swapImg(this._bgImg, bg);
    this._bgImg.classList.toggle("hidden", portrait || modeB || !bg);

    const fg = this._life.fg_url || place?.fg_url || null;
    if (!modeB && !portrait) this._swapImg(this._fgImg, fg);
    this._fgImg.classList.toggle("hidden", portrait || modeB || !fg);

    const stems = [`aria_${String(this._life.posture || "").toLowerCase()}`, `aria_${this._state.toLowerCase()}`, "aria_idle", "aria"];
    const sp = this._vrmReady ? null : ((place && findUrlByStem(place.sprites, stems)) || findFlatAsset(this._scenes, stems));
    this._swapImg(this._spriteImg, sp);
    this._spriteWrap.classList.toggle("hidden", !sp);

    const ax = portrait ? 0.33 : Number(this._life.anchor_x ?? 0.31);
    const ay = portrait ? 0.80 : Number(this._life.anchor_y ?? 0.72);
    const sc = portrait ? 1.05 : Number(this._life.anchor_scale ?? 1.0);
    this._spriteWrap.style.left = `${(ax * 100).toFixed(1)}%`;
    this._spriteWrap.style.bottom = `${Math.max(0, (1 - ay) * 65).toFixed(1)}%`;
    this._spriteWrap.style.setProperty("--anchor-scale", String(sc));
  }

  _pinAlias(id) {
    const raw = String(id || "").toLowerCase();
    if (raw === "study_desk") return "desk";
    if (raw === "lounge_spot") return "bed";
    return raw;
  }

  _applyProjectedPins(items) {
    if (!this._pinEls || !this._pinEls.size || !Array.isArray(items)) return;
    const byId = new Map(items.map((it) => [this._pinAlias(it.id), it]));
    for (const [key, btn] of this._pinEls.entries()) {
      const hit = byId.get(key);
      if (!hit || !hit.visible) { btn.style.display = "none"; continue; }
      btn.style.display = "";
      btn.style.left = `${hit.xPct.toFixed(2)}%`;
      btn.style.top = `${hit.yPct.toFixed(2)}%`;
    }
  }

  _renderMarkers() {
    if (!this._markers) return;
    if (this._stageMode === "portrait") {
      this._markers.textContent = "";
      this._pinEls = new Map();
      return;
    }
    const place = this._activePlace();
    const modeB = this._isModeB();
    const a3d = Array.isArray(place?.anchors_3d) && place.anchors_3d.length ? place.anchors_3d : [];
    const anchors = modeB
      ? (a3d.length ? a3d.map((a) => ({ id: a.id, label: a.label, activity: a.label, x: 0.5, y: 0.5 })) : [])
      : (place?.anchors || []);
    this._markers.textContent = "";
    this._pinEls = new Map();
    for (const a of anchors) {
      const btn = document.createElement("button");
      btn.type = "button";
      const activeId = this._pinAlias(this._life.anchor_id);
      btn.className = `anchor-dot${this._pinAlias(a.id) === activeId ? " active" : ""}`;
      if (modeB) {
        btn.style.display = "none";
      } else {
        btn.style.left = `${(Number(a.x) * 100).toFixed(1)}%`;
        btn.style.top = `${(Number(a.y) * 100).toFixed(1)}%`;
      }
      btn.title = a.activity || a.label;
      btn.setAttribute("aria-label", a.label);
      const lbl = document.createElement("span");
      lbl.className = "anchor-dot-label";
      lbl.textContent = a.label;
      btn.appendChild(lbl);
      btn.addEventListener("click", () => { if (this._interactCb) this._interactCb(a.id); });
      this._pinEls.set(this._pinAlias(a.id), btn);
      this._markers.appendChild(btn);
    }
  }

  _resize() {
    if (!this._root || !this._canvas) return;
    const rect = this._root.getBoundingClientRect();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    this._w = Math.max(1, Math.floor(rect.width));
    this._h = Math.max(1, Math.floor(rect.height));
    this._canvas.width = Math.max(1, Math.floor(this._w * dpr));
    this._canvas.height = Math.max(1, Math.floor(this._h * dpr));
    if (this._ctx) this._ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  _syncLoop() {
    if (document.hidden || !this._root) {
      if (this._raf) { cancelAnimationFrame(this._raf); this._raf = null; }
      return;
    }
    if (!this._raf) {
      this._lastTs = performance.now();
      const tick = (now) => {
        if (document.hidden || !this._root) { this._raf = null; return; }
        const dt = Math.min(0.1, Math.max(0.001, (now - this._lastTs) / 1000));
        this._lastTs = now;
        const speed = this._state === "SPEAKING" ? 1.8 : this._state === "LISTENING" ? 1.35 : this._state === "THINKING" ? 1.15 : 0.72;
        this._t += dt * speed;
        const tx = Number(this._life.anchor_x ?? 0.31), ty = Number(this._life.anchor_y ?? 0.72), ts = Number(this._life.anchor_scale ?? 1.0);
        const lerp = Math.min(1, dt * 4.5);
        this._ax += (tx - this._ax) * lerp;
        this._ay += (ty - this._ay) * lerp;
        this._asc += (ts - this._asc) * lerp;
        this._draw();
        this._raf = requestAnimationFrame(tick);
      };
      this._raf = requestAnimationFrame(tick);
    }
  }

  _drawSky(ctx, w, h, p, warm) {
    const sky = ctx.createLinearGradient(0, 0, w * 0.4, h * 0.75);
    sky.addColorStop(0, p.skyB); sky.addColorStop(1, warm && !p.sun ? "#3b2722" : p.skyA);
    ctx.fillStyle = sky; ctx.fillRect(0, 0, w, h);
    if (p.stars > 0) {
      for (const s of STARS) {
        const tw = 0.45 + 0.55 * Math.sin(this._t * 0.75 + s.p);
        ctx.fillStyle = `rgba(255,250,235,${(p.stars * tw).toFixed(3)})`;
        ctx.beginPath(); ctx.arc(s.x * w, s.y * h, s.r, 0, Math.PI * 2); ctx.fill();
      }
    }
    const ox = w * 0.62, oy = h * (p.sun ? 0.28 : 0.23), mr = Math.min(w, h);
    const glow = ctx.createRadialGradient(ox, oy, mr * 0.02, ox, oy, mr * 0.34);
    glow.addColorStop(0, p.sun ? "rgba(255,246,216,0.52)" : "rgba(220,232,255,0.34)");
    glow.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(ox, oy, mr * 0.34, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = p.sun ? "rgba(255,252,240,0.78)" : "rgba(244,242,226,0.88)";
    ctx.beginPath(); ctx.arc(ox, oy, mr * 0.065, 0, Math.PI * 2); ctx.fill();
    for (const c of CLOUDS) {
      ctx.fillStyle = p.sun ? "rgba(255,255,255,0.22)" : "rgba(180,205,240,0.08)";
      ctx.beginPath(); ctx.ellipse((((c.x + this._t * c.s) % 1.25) - 0.12) * w, c.y * h, c.w * w * 0.5, h * 0.048, 0, 0, Math.PI * 2); ctx.fill();
    }
  }

  _drawMotes(ctx, w, h, color) {
    for (const m of MOTES) {
      const mx = ((m.x + this._t * m.vx * 0.6) % 1.0) * w;
      const my = m.y * h + Math.sin(this._t * 0.5 + m.p) * 14;
      const alpha = 0.16 + 0.16 * Math.sin(this._t * 0.9 + m.p);
      ctx.fillStyle = color.replace("A", alpha.toFixed(3));
      ctx.beginPath(); ctx.arc(mx, my, m.r, 0, Math.PI * 2); ctx.fill();
    }
  }

  _drawHome(ctx, w, h, p, warm) {
    const wall = ctx.createLinearGradient(0, 0, w, h);
    wall.addColorStop(0, warm ? "#2b1d18" : p.wallA); wall.addColorStop(1, warm ? "#130d0b" : p.wallB);
    ctx.fillStyle = wall; ctx.fillRect(0, 0, w, h);
    const wx = Math.round(w * 0.03), wy = Math.round(h * 0.07), ww = Math.round(w * 0.94), wh = Math.round(h * 0.70);
    ctx.save(); ctx.beginPath(); ctx.roundRect(wx, wy, ww, wh, 18); ctx.clip();
    this._drawSky(ctx, w, h, p, warm);
    ctx.fillStyle = "rgba(16,20,34,0.32)";
    ctx.beginPath(); ctx.moveTo(wx, wy + wh); ctx.quadraticCurveTo(wx + ww * 0.25, wy + wh * 0.68, wx + ww * 0.54, wy + wh * 0.80); ctx.quadraticCurveTo(wx + ww * 0.80, wy + wh * 0.65, wx + ww, wy + wh * 0.78); ctx.lineTo(wx + ww, wy + wh); ctx.closePath(); ctx.fill();
    ctx.restore();
    ctx.strokeStyle = "rgba(255,255,255,0.12)"; ctx.lineWidth = 2;
    ctx.beginPath(); ctx.roundRect(wx, wy, ww, wh, 18); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(wx + ww * 0.34, wy); ctx.lineTo(wx + ww * 0.34, wy + wh); ctx.moveTo(wx + ww * 0.67, wy); ctx.lineTo(wx + ww * 0.67, wy + wh); ctx.stroke();
    ctx.fillStyle = p.ray;
    ctx.beginPath(); ctx.moveTo(wx + ww * 0.36, wy); ctx.lineTo(wx + ww * 0.68, wy); ctx.lineTo(w * 1.05, h); ctx.lineTo(w * 0.52, h); ctx.closePath(); ctx.fill();
    const deskY = wy + wh;
    ctx.fillStyle = p.sill; ctx.fillRect(0, deskY, w, h - deskY);
    ctx.fillStyle = "rgba(255,255,255,0.09)"; ctx.fillRect(0, deskY, w, 1.5);
    const lamp = ctx.createRadialGradient(w * 0.14, deskY - 28, 12, w * 0.14, deskY - 28, Math.min(w, h) * 0.42);
    lamp.addColorStop(0, warm ? "rgba(251,188,108,0.36)" : p.lamp); lamp.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = lamp; ctx.fillRect(0, deskY - h * 0.45, w * 0.65, h * 0.65);
    this._drawMotes(ctx, w, h, "rgba(255,248,230,A)");
  }

  _drawGarden(ctx, w, h, p, warm) {
    this._drawSky(ctx, w, h, p, warm);
    // Distant trees & courtyard foliage
    ctx.fillStyle = p.sun ? "#203d34" : "#0e1f1d";
    for (let i = 0; i < 9; i++) {
      const tx = (i / 8) * w + Math.sin(this._t * 0.6 + i) * 4;
      const tr = Math.min(w, h) * (0.14 + (i % 3) * 0.04);
      ctx.beginPath(); ctx.arc(tx, h * 0.62 - (i % 2) * 26, tr, 0, Math.PI * 2); ctx.fill();
    }
    const ground = ctx.createLinearGradient(0, h * 0.64, 0, h);
    ground.addColorStop(0, p.sun ? "#254437" : "#101e1a"); ground.addColorStop(1, "#091210");
    ctx.fillStyle = ground; ctx.fillRect(0, h * 0.64, w, h * 0.36);
    // Stone path
    ctx.fillStyle = "rgba(220,215,198,0.16)";
    ctx.beginPath(); ctx.moveTo(w * 0.36, h * 0.64); ctx.lineTo(w * 0.46, h * 0.64); ctx.lineTo(w * 0.72, h); ctx.lineTo(w * 0.16, h); ctx.closePath(); ctx.fill();
    // Wooden garden bench silhouette
    ctx.fillStyle = "rgba(38,26,20,0.72)";
    ctx.fillRect(w * 0.22, h * 0.72, w * 0.20, 10); ctx.fillRect(w * 0.23, h * 0.73, 6, 36); ctx.fillRect(w * 0.40, h * 0.73, 6, 36);
    this._drawMotes(ctx, w, h, p.sun ? "rgba(245,255,210,A)" : "rgba(180,255,190,A)");
  }

  _drawBeach(ctx, w, h, p, warm) {
    this._drawSky(ctx, w, h, p, warm);
    const horY = h * 0.54;
    const sea = ctx.createLinearGradient(0, horY, 0, h);
    sea.addColorStop(0, p.sun ? "#225a82" : "#0b1e38"); sea.addColorStop(1, "#071321");
    ctx.fillStyle = sea; ctx.fillRect(0, horY, w, h - horY);
    // Animated rolling wave shimmer lines
    for (let i = 0; i < 8; i++) {
      const wy = horY + ((i + 0.5) / 8) * (h * 0.30);
      ctx.strokeStyle = `rgba(255,244,225,${(0.18 - i * 0.015).toFixed(3)})`; ctx.lineWidth = 1.6;
      ctx.beginPath();
      for (let x = 0; x <= w; x += 28) {
        const y = wy + Math.sin(x * 0.014 + this._t * (0.9 + i * 0.12) + i) * (2 + i * 0.5);
        if (x === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
    // Pier deck & railing
    const railY = h * 0.74;
    ctx.fillStyle = "rgba(26,18,16,0.82)"; ctx.fillRect(0, railY + 26, w, h - railY);
    ctx.fillStyle = "rgba(255,235,210,0.18)"; ctx.fillRect(0, railY - 12, w, 5);
    for (let px = w * 0.08; px < w; px += w * 0.18) {
      ctx.fillStyle = "rgba(20,14,12,0.80)"; ctx.fillRect(px, railY - 12, 8, 42);
    }
    this._drawMotes(ctx, w, h, "rgba(255,240,215,A)");
  }

  _drawLab(ctx, w, h, p, warm) {
    const bg = ctx.createLinearGradient(0, 0, w, h);
    bg.addColorStop(0, warm ? "#1c181d" : "#0b1424"); bg.addColorStop(1, "#060911");
    ctx.fillStyle = bg; ctx.fillRect(0, 0, w, h);
    // Subtle studio grid
    ctx.strokeStyle = "rgba(125,211,252,0.06)"; ctx.lineWidth = 1;
    const step = 48;
    for (let x = 0; x < w; x += step) { ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, h); ctx.stroke(); }
    for (let y = 0; y < h; y += step) { ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke(); }
    // Glowing monitor panels & workbench
    const mg = ctx.createRadialGradient(w * 0.44, h * 0.42, 20, w * 0.44, h * 0.42, Math.min(w, h) * 0.48);
    mg.addColorStop(0, warm ? "rgba(245,185,95,0.20)" : "rgba(125,211,252,0.20)"); mg.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = mg; ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = "rgba(20,30,48,0.62)"; ctx.strokeStyle = "rgba(125,211,252,0.22)"; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.roundRect(w * 0.34, h * 0.24, w * 0.24, h * 0.24, 10); ctx.fill(); ctx.stroke();
    ctx.beginPath(); ctx.roundRect(w * 0.08, h * 0.26, w * 0.20, h * 0.28, 10); ctx.fill(); ctx.stroke();
    ctx.fillStyle = "rgba(12,16,26,0.88)"; ctx.fillRect(0, h * 0.72, w, h * 0.28);
    ctx.fillStyle = "rgba(125,211,252,0.18)"; ctx.fillRect(0, h * 0.72, w, 1.5);
    this._drawMotes(ctx, w, h, warm ? "rgba(255,210,145,A)" : "rgba(140,220,255,A)");
  }

  _drawPortraitBackdrop(ctx, w, h, warm) {
    const base = ctx.createLinearGradient(0, 0, w, h);
    if (warm) {
      base.addColorStop(0, "#241916");
      base.addColorStop(0.55, "#191112");
      base.addColorStop(1, "#0f0a0a");
    } else {
      base.addColorStop(0, "#141c33");
      base.addColorStop(0.55, "#0d1324");
      base.addColorStop(1, "#070a13");
    }
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, w, h);
    const breathe = 1 + 0.03 * Math.sin(this._t * 0.9);
    const cx = w * 0.33, cy = h * 0.42, rad = Math.max(w, h) * 0.46 * breathe;
    const key = ctx.createRadialGradient(cx, cy, rad * 0.04, cx, cy, rad);
    if (warm) {
      key.addColorStop(0, "rgba(245,185,95,0.22)");
      key.addColorStop(0.42, "rgba(186,120,76,0.10)");
      key.addColorStop(1, "rgba(0,0,0,0)");
    } else {
      key.addColorStop(0, "rgba(116,138,224,0.22)");
      key.addColorStop(0.42, "rgba(96,124,188,0.10)");
      key.addColorStop(1, "rgba(0,0,0,0)");
    }
    ctx.fillStyle = key;
    ctx.fillRect(0, 0, w, h);
    const rim = ctx.createRadialGradient(w * 0.14, h * 0.22, 10, w * 0.14, h * 0.22, Math.min(w, h) * 0.55);
    rim.addColorStop(0, warm ? "rgba(255,214,165,0.11)" : "rgba(148,176,255,0.10)");
    rim.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = rim;
    ctx.fillRect(0, 0, w, h);
  }

  _draw() {
    const ctx = this._ctx;
    if (!ctx) return;
    const w = this._w, h = this._h, warm = this._theme === "warm";
    const p = SLOTS[this._life.time_slot] || SLOTS.night;
    const pid = this._life.place_id || "home";
    ctx.clearRect(0, 0, w, h);
    if (this._stageMode === "portrait") {
      this._drawPortraitBackdrop(ctx, w, h, warm);
      return;
    }
    if (this._isModeB()) return;
    if (!this._hasBg) {
      if (pid === "garden") this._drawGarden(ctx, w, h, p, warm);
      else if (pid === "beach") this._drawBeach(ctx, w, h, p, warm);
      else if (pid === "lab") this._drawLab(ctx, w, h, p, warm);
      else this._drawHome(ctx, w, h, p, warm);
    }
    if (this._vrmReady || !this._spriteWrap || !this._spriteWrap.classList.contains("hidden")) return;

    // Subtle organic ambient presence glow smoothly following the active object anchor
    const cx = w * this._ax, cy = h * (this._ay - 0.14), r = Math.min(w, h) * 0.14 * this._asc;
    const breathe = 1 + 0.045 * Math.sin(this._t * 1.4);
    const lvl = this._state === "SPEAKING" ? Math.max(this._audio, 0.25 + 0.22 * Math.sin(this._t * 4.5)) : this._audio;
    const accent = this._state === "WAITING_APPROVAL" ? "#f5b95f" : warm ? "#f5b95f" : p.orb;
    const halo = ctx.createRadialGradient(cx, cy, r * 0.06, cx, cy, r * (1.7 + lvl * 0.35) * breathe);
    halo.addColorStop(0, `${accent}${this._state === "LISTENING" ? "3a" : "28"}`);
    halo.addColorStop(0.5, `${accent}12`); halo.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = halo; ctx.beginPath(); ctx.arc(cx, cy, r * 2.2, 0, Math.PI * 2); ctx.fill();
    if (this._state === "SPEAKING" || this._state === "THINKING" || this._state === "LISTENING") {
      const rings = this._state === "SPEAKING" ? 3 : 2;
      for (let i = 0; i < rings; i++) {
        const ph = (this._t * 0.5 + i / rings) % 1;
        ctx.strokeStyle = `${accent}${Math.round((1 - ph) * 58).toString(16).padStart(2, "0")}`;
        ctx.lineWidth = 1.25;
        ctx.beginPath(); ctx.arc(cx, cy, r * (0.45 + ph * (0.85 + lvl * 0.35)), 0, Math.PI * 2); ctx.stroke();
      }
    }
  }

  destroy() {
    if (this._raf) { cancelAnimationFrame(this._raf); this._raf = null; }
    if (this._ro) { this._ro.disconnect(); this._ro = null; }
    window.removeEventListener("resize", this._onResize);
    document.removeEventListener("visibilitychange", this._onVis);
    if (this._vrm) { this._vrm.destroy(); this._vrm = null; }
    this._vrmReady = false;
    this._vrmInitStarted = false;
    if (this._root) this._root.removeEventListener("click", this._onStageClick);
    this._root = this._canvas = this._ctx = this._bgImg = this._vrmCanvas = this._fgImg = this._spriteImg = this._spriteWrap = this._markers = null;
  }
}

export const AriaPresence = new PresenceController();
window.AriaPresence = AriaPresence;
