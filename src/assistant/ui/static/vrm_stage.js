// Offline 2D-Anime MToon cel-shaded 3D .vrm stage (Layer 2, RTX 3050 6GB guardrails).
// 2-Mode Camera: compact "room" living (~39% viewport height) <-> "closeup" portrait focus.

import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";
import { VRMMotionController } from "./vrm_motion.js";

const IDLE_FRAME_MS = 1000 / 30;   // 30 FPS settled in room idle
const ACTIVE_FRAME_MS = 1000 / 60; // 60 FPS closeup / transitioning / speaking / listening
const GAZE_HOLD_MS = 3200;         // Return gaze to room ~3s after speaking/listening ends
const EXPR_KEYS = ["neutral", "happy", "angry", "sad", "relaxed", "surprised", "lookUp", "lookDown", "lookLeft", "lookRight"];
// Map VRM 1.0 preset names <-> VRM 0.x legacy aliases so both model specs animate richly.
const VRM0_MAP = { happy: "joy", sad: "sorrow", relaxed: "fun", angry: "angry", surprised: "surprised", neutral: "neutral" };
const ROOM_CAM = { camZMul: 4.55, focusRatio: 0.64 };     // ~50% height grounded below mid-thigh/knees
const CLOSEUP_CAM = { camZMul: 0.90, focusRatio: 0.80 };  // Chest/shoulders-up portrait focus
const ACTIVITY_GAZE = {
  desk: { yaw: 0.42, pitch: -0.22 },
  window: { yaw: -0.58, pitch: 0.08 },
  bed: { yaw: 0.25, pitch: -0.14 },
  workbench: { yaw: 0.45, pitch: -0.20 },
  monitors: { yaw: -0.35, pitch: -0.05 },
  whiteboard: { yaw: 0.30, pitch: 0.06 },
  bench: { yaw: -0.28, pitch: -0.12 },
  railing: { yaw: 0.50, pitch: 0.02 },
};
const lerp = (a, b, t) => a + (b - a) * t;
const springK = (lambda, dt) => 1 - Math.exp(-lambda * dt);

function applyAnimeCelStyle(root) {
  const seen = new Set();
  root.traverse((obj) => {
    obj.frustumCulled = false;
    if (!obj.isMesh || !obj.material) return;
    const mats = Array.isArray(obj.material) ? obj.material : [obj.material];
    for (const mat of mats) {
      if (!mat || seen.has(mat)) continue;
      seen.add(mat);
      if (mat.isMToonMaterial || "shadingToonyFactor" in mat) {
        mat.shadingToonyFactor = 0.94;
        mat.shadingShiftFactor = -0.08;
        if ("rimLightingMixFactor" in mat) mat.rimLightingMixFactor = 0.12;
        if ("parametricRimFresnelPowerFactor" in mat) mat.parametricRimFresnelPowerFactor = 8.0;
        if ("parametricRimLiftFactor" in mat) mat.parametricRimLiftFactor = 0.05;
        mat.outlineWidthMode = "worldCoordinates";
        mat.outlineWidthFactor = 0.0028;
        if (mat.outlineColor && typeof mat.outlineColor.set === "function") mat.outlineColor.set("#1c1824");
        mat.outlineLightingMixFactor = 0.25;
        mat.needsUpdate = true;
      } else {
        if ("roughness" in mat) mat.roughness = 1.0;
        if ("metalness" in mat) mat.metalness = 0.0;
        mat.needsUpdate = true;
      }
    }
  });
}

function boostBlend(rawBlend) {
  const out = {};
  let maxVal = 0;
  for (const [k, v] of Object.entries(rawBlend || {})) {
    if (typeof v !== "number") continue;
    const c = Math.max(0, Math.min(1, v));
    out[k] = c;
    if (k !== "neutral" && c > maxVal) maxVal = c;
  }
  // Lift faint non-neutral emotions into expressive 0.55..0.85 anime visibility band.
  if (maxVal > 0.05 && maxVal < 0.62) {
    const scale = Math.min(1.85, 0.72 / maxVal);
    for (const k of Object.keys(out)) {
      if (k !== "neutral" && out[k] > 0.05) out[k] = Math.min(0.85, out[k] * scale);
    }
  }
  return out;
}

export class VRMStage {
  constructor(canvas, opts = {}) {
    this._canvas = canvas;
    this._vrmUrl = opts.vrmUrl || "/api/entities/aria/avatar";
    this._exprUrl = opts.exprUrl || "/api/entities/aria/expressions";
    this._renderer = this._scene = this._camera = this._vrm = this._raf = this._lookObj = this._faceFill = null;
    this._expressions = {};
    this._motion = new VRMMotionController();
    this._curBlend = { neutral: 1.0 }; this._targetBlend = { happy: 0.55, relaxed: 0.35 };
    this._targetTilt = 0.03; this._curTilt = 0;
    this._state = "IDLE"; this._mouthTarget = 0; this._mouthCur = 0;
    this._ax = 0.32; this._ay = 0.72; this._asc = 1.0;
    this._tx = 0.32; this._ty = 0.72; this._tsc = 1.0;
    this._anchorId = ""; this._posture = "at_desk";
    this._viewMode = "room"; this._viewLocked = false; this._idleSince = performance.now();
    this._gazeUserUntil = 0; this._reactionUntil = 0;
    this._modelH = 1.6; this._modelMinY = 0; this._modelCenterX = 0;
    this._camZ = 7.3; this._camY = 1.02; this._camX = 0;
    this._t = 0; this._lastTs = 0; this._lastDraw = 0;
    this._nextBlink = 2.6 + Math.random() * 2.8; this._blinkT = -1; this._doubleBlink = false;
    this._idleYaw = 0; this._idlePitch = 0; this._nextLook = 2.0;
    this._lookTarget = new THREE.Vector3(0, 1.30, 2.2);
    this._disposed = false;
    this._onVis = () => this._syncLoop();
    this._onResize = () => this.resize();
  }

  async init() {
    if (this._disposed) return false;
    try {
      const exprRes = await fetch(this._exprUrl, { cache: "no-store" });
      if (exprRes.ok) this._expressions = await exprRes.json();
    } catch (_e) {}

    if (THREE.ColorManagement) THREE.ColorManagement.enabled = true;
    this._renderer = new THREE.WebGLRenderer({ canvas: this._canvas, alpha: true, antialias: true, powerPreference: "default" });
    this._renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    this._renderer.outputColorSpace = THREE.SRGBColorSpace;
    this._renderer.toneMapping = THREE.NoToneMapping;
    this._renderer.setClearColor(0x000000, 0);

    this._scene = new THREE.Scene();
    this._camera = new THREE.PerspectiveCamera(24, 16 / 9, 0.05, 40.0);
    const key = new THREE.DirectionalLight(0xfff6eb, 0.62);
    key.position.set(1.0, 1.8, 3.0);
    this._faceFill = new THREE.PointLight(0xffe8d2, 0.25, 4.0);
    this._faceFill.position.set(0, 1.45, 1.6);
    this._scene.add(new THREE.AmbientLight(0xffffff, 0.94), key, this._faceFill);

    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));
    const gltf = await new Promise((resolve, reject) => loader.load(this._vrmUrl, resolve, undefined, reject));
    if (this._disposed) return false;
    const vrm = gltf.userData.vrm;
    if (!vrm) throw new Error("Loaded GLB did not contain VRM metadata.");
    VRMUtils.removeUnnecessaryVertices(gltf.scene);
    VRMUtils.removeUnnecessaryJoints(gltf.scene);
    if (VRMUtils.rotateVRM0) VRMUtils.rotateVRM0(vrm);
    applyAnimeCelStyle(vrm.scene);

    vrm.scene.updateMatrixWorld(true);
    const rawBox = new THREE.Box3().setFromObject(vrm.scene);
    const rawSize = new THREE.Vector3(), rawCenter = new THREE.Vector3();
    rawBox.getSize(rawSize); rawBox.getCenter(rawCenter);
    const normScale = rawSize.y > 0.05 ? 1.6 / rawSize.y : 1.0;
    vrm.scene.scale.setScalar(normScale);
    vrm.scene.position.set(-rawCenter.x * normScale, -rawBox.min.y * normScale, -rawCenter.z * normScale);
    vrm.scene.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(vrm.scene);
    const sz = new THREE.Vector3(), ctr = new THREE.Vector3();
    box.getSize(sz); box.getCenter(ctr);
    this._normScale = normScale;
    this._modelH = Math.max(0.5, sz.y);
    this._modelMinY = box.min.y;
    this._modelCenterX = ctr.x;
    this._camY = this._modelMinY + this._modelH * ROOM_CAM.focusRatio;
    this._camZ = this._modelH * ROOM_CAM.camZMul;

    this._vrm = vrm;
    this._scene.add(vrm.scene);
    this._motion.triggerGreeting(1.6);
    if (vrm.lookAt) {
      this._lookObj = new THREE.Object3D();
      this._lookObj.position.copy(this._lookTarget);
      this._scene.add(this._lookObj);
      vrm.lookAt.target = this._lookObj;
    }
    this.resize();
    this._update(0.016);
    this._renderer.render(this._scene, this._camera);
    window.addEventListener("resize", this._onResize);
    document.addEventListener("visibilitychange", this._onVis);
    this._syncLoop();
    return true;
  }

  resize() {
    if (!this._renderer || !this._camera || !this._canvas?.parentElement) return;
    const rect = this._canvas.parentElement.getBoundingClientRect();
    const w = Math.max(1, Math.floor(rect.width)), h = Math.max(1, Math.floor(rect.height));
    this._renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
    this._renderer.setSize(w, h, false);
    this._camera.aspect = w / h;
    this._camera.updateProjectionMatrix();
  }

  triggerGreeting() { this._motion.triggerGreeting(1.6); }
  triggerReaction(durationMs = 3000) {
    const ms = Math.max(800, Math.min(4500, Number(durationMs) || 3000));
    const until = performance.now() + ms;
    this._gazeUserUntil = Math.max(this._gazeUserUntil, until);
    this._reactionUntil = Math.max(this._reactionUntil, until);
    if (this._motion.triggerReaction) this._motion.triggerReaction(ms / 1000);
  }
  registerMotionClip(state, clip) { this._motion.registerClip(state, clip); }
  getViewMode() { return this._viewMode; }

  setViewMode(mode, opts = {}) {
    const next = String(mode || "room").toLowerCase() === "closeup" ? "closeup" : "room";
    this._viewMode = next;
    this._viewLocked = Boolean(opts.locked) && next === "closeup";
    if (next === "room") this._viewLocked = false;
    if (this._canvas?.parentElement) this._canvas.parentElement.dataset.view = next;
    this._idleSince = performance.now();
  }

  toggleViewMode() {
    const next = this._viewMode === "closeup" ? "room" : "closeup";
    this.setViewMode(next, { locked: next === "closeup" });
    return next;
  }

  setState(next) {
    this._state = String(next || "IDLE").toUpperCase();
    this._motion.setState(this._state);
    if (this._state === "SPEAKING" || this._state === "LISTENING") {
      // Never auto-zoom camera to closeup on mic/speech; only turn gaze warmly toward user.
      this._gazeUserUntil = performance.now() + GAZE_HOLD_MS;
    } else if (this._state === "THINKING") {
      this.setExpression("thinking", undefined, { react: false });
    } else if (this._state === "IDLE") {
      if (this._targetBlend === this._expressions.thinking?.blend) this.setExpression("soft_smile", undefined, { react: false });
    }
  }

  setLife(life) {
    if (!life || typeof life !== "object") return;
    if (life.anchor_id && this._anchorId && life.anchor_id !== this._anchorId) {
      this._viewLocked = false;
      this._viewMode = "room";
      if (this._canvas?.parentElement) this._canvas.parentElement.dataset.view = "room";
    }
    if (life.anchor_id) this._anchorId = String(life.anchor_id);
    if (life.anchor_x !== undefined) this._tx = Math.max(0.10, Math.min(0.85, Number(life.anchor_x) || 0.32));
    if (life.anchor_y !== undefined) this._ty = Math.max(0.20, Math.min(0.95, Number(life.anchor_y) || 0.72));
    if (life.anchor_scale !== undefined) this._tsc = Math.max(0.7, Math.min(1.4, Number(life.anchor_scale) || 1.0));
    if (life.posture) {
      this._posture = String(life.posture).toLowerCase();
      this._motion.setPosture(this._posture);
    }
  }

  setAudioLevel(level) {
    this._mouthTarget = Math.max(0, Math.min(1, Number(level) || 0));
    if (this._mouthTarget > 0.04) this._idleSince = performance.now();
  }

  setExpression(name, spec, opts = {}) {
    const key = String(name || "soft_smile").toLowerCase();
    const entry = spec && typeof spec === "object" ? spec : (this._expressions[key] || this._expressions.soft_smile || this._expressions.neutral || { blend: { happy: 0.45, relaxed: 0.35 }, head_tilt: 0.04 });
    const blend = entry.blend && typeof entry.blend === "object" ? entry.blend : entry;
    this._targetBlend = boostBlend(blend);
    this._targetTilt = typeof entry.head_tilt === "number" ? entry.head_tilt : 0;
    if (opts.react !== false && key !== "thinking") this.triggerReaction(3000);
  }

  _setExprCompat(em, name, val) {
    const v = Math.max(0, Math.min(1, val));
    try { em.setValue(name, v); } catch (_e) {}
    const legacy = VRM0_MAP[name];
    if (legacy && legacy !== name) {
      try { em.setValue(legacy, v); } catch (_e) {}
    }
  }

  _syncLoop() {
    if (document.hidden || this._disposed) {
      if (this._raf) { cancelAnimationFrame(this._raf); this._raf = null; }
      return;
    }
    if (!this._raf) {
      this._lastTs = performance.now();
      const tick = (now) => {
        if (document.hidden || this._disposed) { this._raf = null; return; }
        this._raf = requestAnimationFrame(tick);
        const tgtZ = this._modelH * (this._viewMode === "closeup" ? CLOSEUP_CAM.camZMul : ROOM_CAM.camZMul);
        const moving = Math.abs(this._tx - this._ax) > 0.004 || Math.abs(this._camZ - tgtZ) > 0.02;
        const active = this._viewMode === "closeup" || this._state === "SPEAKING" || this._state === "LISTENING" || this._mouthTarget > 0.02 || this._mouthCur > 0.02 || moving || now < this._reactionUntil;
        if (now - this._lastDraw < (active ? ACTIVE_FRAME_MS : IDLE_FRAME_MS)) return;
        const dt = Math.min(0.08, Math.max(0.001, (now - this._lastTs) / 1000));
        this._lastTs = now; this._lastDraw = now;
        this._update(dt);
        this._renderer.render(this._scene, this._camera);
      };
      this._raf = requestAnimationFrame(tick);
    }
  }

  _update(dt) {
    const vrm = this._vrm;
    if (!vrm) return;
    this._t += dt;

    const isClose = this._viewMode === "closeup";
    const camCfg = isClose ? CLOSEUP_CAM : ROOM_CAM;
    const sk = springK(isClose ? 5.2 : 3.4, dt);
    const ak = springK(4.2, dt);
    this._ax = lerp(this._ax, isClose ? 0.34 : this._tx, ak);
    this._ay = lerp(this._ay, this._ty, ak);
    this._asc = lerp(this._asc, this._tsc, ak);
    this._camZ = lerp(this._camZ, this._modelH * camCfg.camZMul, sk);
    this._camY = lerp(this._camY, this._modelMinY + this._modelH * camCfg.focusRatio, sk);

    const fovRad = THREE.MathUtils.degToRad(this._camera.fov);
    const visH = 2 * this._camZ * Math.tan(fovRad / 2);
    const visW = visH * this._camera.aspect;
    const worldX = (this._ax - 0.5) * visW;
    // Anchor bottom edge of model cleanly near viewport bottom so she feels grounded in the room.
    const bottomDrop = isClose ? 0 : (this._camY - visH * 0.5) - this._modelH * 0.22;
    vrm.scene.position.set(worldX - this._modelCenterX, isClose ? 0 : Math.min(0, bottomDrop), 0);
    vrm.scene.scale.setScalar((this._normScale || 1.0) * this._asc);
    this._camera.position.set(0, this._camY, this._camZ);
    this._camera.lookAt(0, this._camY - (isClose ? 0.02 : 0.03), 0);

    if (this._faceFill) {
      this._faceFill.position.set(worldX, this._camY + 0.08, 1.35);
      this._faceFill.intensity = lerp(this._faceFill.intensity, isClose ? 0.92 : 0.32, sk);
    }

    const lookAtUser = isClose || this._state === "LISTENING" || this._state === "SPEAKING" || performance.now() < this._gazeUserUntil;
    this._curTilt = lerp(this._curTilt, this._targetTilt, springK(6.0, dt));
    this._motion.setHeadTilt(this._curTilt);
    this._motion.setMouthLevel(this._mouthCur);
    if (this._motion.setCloseup) this._motion.setCloseup(isClose);
    if (this._motion.setLookAtUser) this._motion.setLookAtUser(lookAtUser);
    this._motion.update(vrm, dt);

    if (this._lookObj) {
      if (lookAtUser) {
        this._idleYaw = lerp(this._idleYaw, 0, springK(5.0, dt));
        this._idlePitch = lerp(this._idlePitch, 0.02, springK(5.0, dt));
      } else if (this._state === "THINKING") {
        this._idleYaw = lerp(this._idleYaw, -0.34, springK(4.0, dt));
        this._idlePitch = lerp(this._idlePitch, 0.18, springK(4.0, dt));
      } else if (this._t >= this._nextLook) {
        // Natural idle gaze: mostly toward current room activity, occasional brief glance toward user.
        const act = ACTIVITY_GAZE[this._anchorId] || { yaw: 0.38, pitch: -0.14 };
        const briefUserGlance = Math.random() < 0.22;
        this._nextLook = this._t + (briefUserGlance ? 1.8 : 3.6 + Math.random() * 3.8);
        this._idleYaw = briefUserGlance ? (Math.random() - 0.5) * 0.18 : act.yaw + (Math.random() - 0.5) * 0.28;
        this._idlePitch = briefUserGlance ? 0.02 : act.pitch + (Math.random() - 0.5) * 0.12;
      }
      this._lookTarget.set(worldX + this._idleYaw, this._camY + this._idlePitch, this._camZ + 0.5);
      this._lookObj.position.lerp(this._lookTarget, springK(3.2, dt));
    }

    const em = vrm.expressionManager;
    if (em) {
      const rate = this._mouthTarget > this._mouthCur ? 0.62 : 0.30;
      this._mouthCur = lerp(this._mouthCur, this._mouthTarget, rate);
      if (this._mouthTarget === 0 && this._mouthCur < 0.02) this._mouthCur = 0;
      const m = this._mouthCur > 0 ? Math.pow(this._mouthCur, 0.65) : 0;

      const ek = springK(7.5, dt);
      for (const name of EXPR_KEYS) {
        let tgt = Number(this._targetBlend[name] || 0);
        // Live speaking micro-expression pulses driven by vocal loudness peaks
        if (m > 0.18 && name === "happy") tgt = Math.min(0.9, tgt + m * 0.16);
        if (m > 0.45 && name === "surprised") tgt = Math.min(0.65, tgt + (m - 0.4) * 0.28);
        this._curBlend[name] = lerp(Number(this._curBlend[name] || 0), tgt, ek);
        this._setExprCompat(em, name, this._curBlend[name]);
      }

      // Natural blinking with occasional quick double-blink
      let blinkVal = Number(this._targetBlend.blink || 0);
      if (this._t >= this._nextBlink && this._blinkT < 0) {
        this._blinkT = 0;
        this._doubleBlink = Math.random() < 0.22;
        this._nextBlink = this._t + 2.6 + Math.random() * 3.4;
      }
      if (this._blinkT >= 0) {
        this._blinkT += dt;
        const dur = this._doubleBlink ? 0.34 : 0.16;
        if (this._blinkT >= dur) { this._blinkT = -1; this._doubleBlink = false; }
        else if (!this._doubleBlink) blinkVal = Math.max(blinkVal, Math.sin((this._blinkT / 0.16) * Math.PI));
        else {
          const p = this._blinkT < 0.14 ? this._blinkT / 0.14 : (this._blinkT > 0.20 ? (this._blinkT - 0.20) / 0.14 : 0);
          blinkVal = Math.max(blinkVal, p > 0 ? Math.sin(Math.min(1, p) * Math.PI) : 0);
        }
      }
      try { em.setValue("blink", blinkVal); } catch (_e) {}

      const active = m > 0.08;
      try {
        em.setValue("aa", active ? m * (0.72 + 0.26 * Math.sin(this._t * 16.5)) : m * 0.5);
        em.setValue("oh", active ? m * Math.max(0, Math.sin(this._t * 11.2 + 1.1)) * 0.52 : 0);
        em.setValue("ih", active ? m * Math.max(0, Math.cos(this._t * 13.4)) * 0.38 : 0);
      } catch (_e) {}
    }

    if (vrm.springBoneManager) {
      const windX = Math.sin(this._t * 0.9) * 0.015;
      for (const j of vrm.springBoneManager.joints || []) {
        if (j?.settings?.gravityDir) j.settings.gravityDir.set(windX, -1, Math.cos(this._t * 0.6) * 0.008).normalize();
      }
    }
    vrm.update(dt);
  }

  destroy() {
    this._disposed = true;
    if (this._raf) { cancelAnimationFrame(this._raf); this._raf = null; }
    window.removeEventListener("resize", this._onResize);
    document.removeEventListener("visibilitychange", this._onVis);
    if (this._renderer) { this._renderer.dispose(); this._renderer = null; }
    this._scene = this._camera = this._vrm = this._faceFill = null;
  }
}
