// Offline 2D-Anime MToon cel-shaded 3D .vrm stage (Layer 2, RTX 3050 6GB guardrails).
// Loaded dynamically ONLY when vendored three/three-vrm ESM modules and avatar.vrm exist.

import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";

const IDLE_FRAME_MS = 1000 / 30;   // 30 FPS idle
const ACTIVE_FRAME_MS = 1000 / 60; // 60 FPS speaking or moving
const EXPR_KEYS = ["neutral", "happy", "angry", "sad", "relaxed", "surprised", "lookUp", "lookDown", "lookLeft", "lookRight"];
// VRM normalized rest pose = T-pose facing +Z: leftUpperArm (-Z = down), rightUpperArm (+Z = down).
const POSTURES = {
  at_desk:          { focusRatio: 0.68, camZMul: 1.88, spineX: 0.03, armDrop: 1.18, elbowX: -0.35, shoulderDrop: 0.06, handZ: 0.12 },
  seated_alert:     { focusRatio: 0.68, camZMul: 1.88, spineX: 0.02, armDrop: 1.18, elbowX: -0.32, shoulderDrop: 0.05, handZ: 0.10 },
  seated_focused:   { focusRatio: 0.69, camZMul: 1.84, spineX: 0.05, armDrop: 1.16, elbowX: -0.38, shoulderDrop: 0.06, handZ: 0.12 },
  standing_window:  { focusRatio: 0.60, camZMul: 2.25, spineX: -0.01, armDrop: 1.24, elbowX: -0.14, shoulderDrop: 0.04, handZ: 0.05 },
  standing_relaxed: { focusRatio: 0.60, camZMul: 2.25, spineX: 0.0, armDrop: 1.25, elbowX: -0.12, shoulderDrop: 0.04, handZ: 0.04 },
  standing_focused: { focusRatio: 0.62, camZMul: 2.18, spineX: 0.02, armDrop: 1.22, elbowX: -0.18, shoulderDrop: 0.04, handZ: 0.06 },
  relaxed_upright:  { focusRatio: 0.62, camZMul: 2.15, spineX: -0.01, armDrop: 1.24, elbowX: -0.14, shoulderDrop: 0.04, handZ: 0.05 },
  seated_relaxed:   { focusRatio: 0.66, camZMul: 1.95, spineX: -0.02, armDrop: 1.22, elbowX: -0.26, shoulderDrop: 0.06, handZ: 0.08 },
  seated_cozy:      { focusRatio: 0.66, camZMul: 1.95, spineX: -0.03, armDrop: 1.23, elbowX: -0.28, shoulderDrop: 0.07, handZ: 0.09 },
  soft_rest:        { focusRatio: 0.64, camZMul: 1.98, spineX: -0.04, armDrop: 1.26, elbowX: -0.20, shoulderDrop: 0.07, handZ: 0.06 },
  leaning_back:     { focusRatio: 0.64, camZMul: 2.10, spineX: -0.04, armDrop: 1.24, elbowX: -0.18, shoulderDrop: 0.05, handZ: 0.05 },
  leaning_in:       { focusRatio: 0.68, camZMul: 1.88, spineX: 0.06, armDrop: 1.18, elbowX: -0.34, shoulderDrop: 0.05, handZ: 0.10 },
};
const lerp = (a, b, t) => a + (b - a) * t;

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

export class VRMStage {
  constructor(canvas, opts = {}) {
    this._canvas = canvas;
    this._vrmUrl = opts.vrmUrl || "/api/entities/aria/avatar";
    this._exprUrl = opts.exprUrl || "/api/entities/aria/expressions";
    this._renderer = this._scene = this._camera = this._vrm = this._raf = this._lookObj = null;
    this._expressions = {};
    this._curBlend = { neutral: 1.0 }; this._targetBlend = { neutral: 1.0 };
    this._targetTilt = 0; this._curTilt = 0;
    this._state = "IDLE"; this._mouthTarget = 0; this._mouthCur = 0;
    this._ax = 0.32; this._ay = 0.72; this._asc = 1.0;
    this._tx = 0.32; this._ty = 0.72; this._tsc = 1.0;
    this._posture = "at_desk";
    this._modelH = 1.6; this._modelMinY = 0; this._modelCenterX = 0;
    this._camZ = 3.0; this._camY = 1.08;
    this._spineX = 0.03; this._armDrop = 1.18; this._elbowX = -0.32; this._shoulderDrop = 0.05; this._handZ = 0.10;
    this._t = 0; this._lastTs = 0; this._lastDraw = 0;
    this._nextBlink = 2.6 + Math.random() * 2.8; this._blinkT = -1;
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
    this._renderer.toneMapping = THREE.NoToneMapping; // Crisp vibrant 2D anime colors
    this._renderer.setClearColor(0x000000, 0);

    this._scene = new THREE.Scene();
    this._camera = new THREE.PerspectiveCamera(24, 16 / 9, 0.05, 30.0); // Flat anime narrow FOV
    const key = new THREE.DirectionalLight(0xfff6eb, 0.58);
    key.position.set(1.0, 1.8, 3.0);
    this._scene.add(new THREE.AmbientLight(0xffffff, 0.92), key);

    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));
    const gltf = await new Promise((resolve, reject) => loader.load(this._vrmUrl, resolve, undefined, reject));
    if (this._disposed) return false;
    const vrm = gltf.userData.vrm;
    if (!vrm) throw new Error("Loaded GLB did not contain VRM metadata.");
    VRMUtils.removeUnnecessaryVertices(gltf.scene);
    VRMUtils.removeUnnecessaryJoints(gltf.scene);
    if (VRMUtils.rotateVRM0) VRMUtils.rotateVRM0(vrm); // Always face camera (+Z)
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
    this._camY = this._modelMinY + this._modelH * 0.66;
    this._camZ = this._modelH * 1.92;

    this._vrm = vrm;
    this._scene.add(vrm.scene);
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

  setState(next) {
    this._state = String(next || "IDLE").toUpperCase();
    if (this._state === "THINKING") this.setExpression("thinking");
    else if (this._state === "IDLE" && this._targetBlend === this._expressions.thinking?.blend) this.setExpression("soft_smile");
  }

  setLife(life) {
    if (!life || typeof life !== "object") return;
    if (life.anchor_x !== undefined) this._tx = Math.max(0.10, Math.min(0.85, Number(life.anchor_x) || 0.32));
    if (life.anchor_y !== undefined) this._ty = Math.max(0.20, Math.min(0.95, Number(life.anchor_y) || 0.72));
    if (life.anchor_scale !== undefined) this._tsc = Math.max(0.7, Math.min(1.4, Number(life.anchor_scale) || 1.0));
    if (life.posture) this._posture = String(life.posture).toLowerCase();
  }

  setAudioLevel(level) { this._mouthTarget = Math.max(0, Math.min(1, Number(level) || 0)); }

  setExpression(name, spec) {
    const key = String(name || "neutral").toLowerCase();
    const entry = spec && typeof spec === "object" ? spec : (this._expressions[key] || this._expressions.neutral || { blend: { neutral: 1.0 }, head_tilt: 0.0 });
    const blend = entry.blend && typeof entry.blend === "object" ? entry.blend : entry;
    this._targetBlend = {};
    for (const [k, v] of Object.entries(blend)) {
      if (typeof v === "number") this._targetBlend[k] = Math.max(0, Math.min(1, v));
    }
    this._targetTilt = typeof entry.head_tilt === "number" ? entry.head_tilt : 0;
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
        const moving = Math.abs(this._tx - this._ax) > 0.004 || Math.abs(this._ty - this._ay) > 0.004;
        const active = this._state === "SPEAKING" || this._mouthTarget > 0.02 || this._mouthCur > 0.02 || moving;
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
    const p = POSTURES[this._posture] || POSTURES.seated_relaxed;
    const k = Math.min(1, dt * 4.2);
    this._ax = lerp(this._ax, this._tx, k); this._ay = lerp(this._ay, this._ty, k); this._asc = lerp(this._asc, this._tsc, k);
    this._camZ = lerp(this._camZ, this._modelH * p.camZMul, k);
    this._camY = lerp(this._camY, this._modelMinY + this._modelH * p.focusRatio, k);
    this._spineX = lerp(this._spineX, p.spineX, k); this._armDrop = lerp(this._armDrop, p.armDrop, k);
    this._elbowX = lerp(this._elbowX, p.elbowX, k); this._shoulderDrop = lerp(this._shoulderDrop, p.shoulderDrop, k);
    this._handZ = lerp(this._handZ, p.handZ, k);

    const fovRad = THREE.MathUtils.degToRad(this._camera.fov);
    const visW = 2 * this._camZ * Math.tan(fovRad / 2) * this._camera.aspect;
    const worldX = (this._ax - 0.5) * visW;
    vrm.scene.position.set(worldX - this._modelCenterX, 0, 0);
    vrm.scene.scale.setScalar((this._normScale || 1.0) * this._asc);
    this._camera.position.set(0, this._camY, this._camZ);
    this._camera.lookAt(0, this._camY - 0.04, 0);

    const h = vrm.humanoid;
    if (h) {
      const breath = Math.sin(this._t * 1.55);
      const spine = h.getNormalizedBoneNode("spine"), chest = h.getNormalizedBoneNode("chest");
      const head = h.getNormalizedBoneNode("head");
      const lSh = h.getNormalizedBoneNode("leftShoulder"), rSh = h.getNormalizedBoneNode("rightShoulder");
      const lArm = h.getNormalizedBoneNode("leftUpperArm"), rArm = h.getNormalizedBoneNode("rightUpperArm");
      const lLow = h.getNormalizedBoneNode("leftLowerArm"), rLow = h.getNormalizedBoneNode("rightLowerArm");
      const lHand = h.getNormalizedBoneNode("leftHand"), rHand = h.getNormalizedBoneNode("rightHand");
      if (spine) spine.rotation.set(this._spineX + breath * 0.012, Math.sin(this._t * 0.45) * 0.018, 0);
      if (chest) chest.rotation.set(breath * 0.018, 0, 0);
      // Downward rest signs for VRM normalized arms (negative Z = left arm down, positive Z = right arm down)
      if (lSh) lSh.rotation.z = -this._shoulderDrop - breath * 0.008;
      if (rSh) rSh.rotation.z = this._shoulderDrop + breath * 0.008;
      if (lArm) lArm.rotation.set(0.06, 0.04, -this._armDrop - breath * 0.014);
      if (rArm) rArm.rotation.set(0.06, -0.04, this._armDrop + breath * 0.014);
      if (lLow) lLow.rotation.set(this._elbowX, 0.08, -0.10);
      if (rLow) rLow.rotation.set(this._elbowX, -0.08, 0.10);
      if (lHand) lHand.rotation.set(0.04, 0, -this._handZ);
      if (rHand) rHand.rotation.set(0.04, 0, this._handZ);
      this._curTilt = lerp(this._curTilt, this._targetTilt, Math.min(1, dt * 6));
      if (head) head.rotation.z = this._curTilt + Math.sin(this._t * 0.7) * 0.015;
    }

    if (this._lookObj) {
      if (this._state === "LISTENING" || this._state === "SPEAKING") {
        this._idleYaw = lerp(this._idleYaw, 0, Math.min(1, dt * 5));
        this._idlePitch = lerp(this._idlePitch, 0.04, Math.min(1, dt * 5));
      } else if (this._t >= this._nextLook) {
        this._nextLook = this._t + 2.8 + Math.random() * 3.4;
        this._idleYaw = (Math.random() - 0.5) * 0.65;
        this._idlePitch = (Math.random() - 0.5) * 0.2;
      }
      this._lookTarget.set(worldX + this._idleYaw, this._camY + this._idlePitch, this._camZ + 0.5);
      this._lookObj.position.lerp(this._lookTarget, Math.min(1, dt * 4));
    }

    const em = vrm.expressionManager;
    if (em) {
      const ek = Math.min(1, dt * 7);
      for (const name of EXPR_KEYS) {
        this._curBlend[name] = lerp(Number(this._curBlend[name] || 0), Number(this._targetBlend[name] || 0), ek);
        try { em.setValue(name, this._curBlend[name]); } catch (_e) {}
      }
      let blinkVal = Number(this._targetBlend.blink || 0);
      if (this._t >= this._nextBlink && this._blinkT < 0) { this._blinkT = 0; this._nextBlink = this._t + 2.8 + Math.random() * 3.6; }
      if (this._blinkT >= 0) {
        this._blinkT += dt;
        if (this._blinkT >= 0.16) this._blinkT = -1;
        else blinkVal = Math.max(blinkVal, Math.sin((this._blinkT / 0.16) * Math.PI));
      }
      try { em.setValue("blink", blinkVal); } catch (_e) {}
      // Snappy asymmetric lip-sync: fast attack (0.62), crisp release (0.30) + dynamic vowel curve
      const rate = this._mouthTarget > this._mouthCur ? 0.62 : 0.30;
      this._mouthCur = lerp(this._mouthCur, this._mouthTarget, rate);
      if (this._mouthTarget === 0 && this._mouthCur < 0.02) this._mouthCur = 0;
      const m = this._mouthCur > 0 ? Math.pow(this._mouthCur, 0.65) : 0;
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
    this._scene = this._camera = this._vrm = null;
  }
}
