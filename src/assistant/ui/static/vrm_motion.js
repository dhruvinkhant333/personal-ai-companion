// Layered anime skeletal + .vrma mocap motion engine for VRM normalized humanoid bones.
// Arms strictly lowered: leftUpperArm.z=-drop, rightUpperArm.z=+drop (1.12..1.28 rad); Y-only elbow flex.

import * as THREE from "three";

const lerp = (a, b, t) => a + (b - a) * t;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const CROSSFADE_S = 0.35;
const KNOWN_VRMA = new Set(["idle", "walk", "sit", "talk", "think", "wave"]);
const POSTURE_BASES = {
  at_desk:         { spineX: 0.03,  armDrop: 1.18, armFwd: -0.08, elbowY: 0.24, shoulderDrop: 0.04, handZ: 0.05 },
  seated_relaxed:  { spineX: -0.02, armDrop: 1.22, armFwd: -0.05, elbowY: 0.18, shoulderDrop: 0.05, handZ: 0.04 },
  standing_window: { spineX: -0.01, armDrop: 1.24, armFwd: -0.04, elbowY: 0.12, shoulderDrop: 0.03, handZ: 0.03 },
  walk:            { spineX: 0.04,  armDrop: 1.26, armFwd: 0.00,  elbowY: 0.18, shoulderDrop: 0.03, handZ: 0.03 },
};
const POSTURE_ALIASES = {
  seated_alert: "at_desk", seated_focused: "at_desk", leaning_in: "at_desk", study_desk: "at_desk",
  seated_cozy: "seated_relaxed", soft_rest: "seated_relaxed", lounge_spot: "seated_relaxed",
  leaning_back: "standing_window", standing_relaxed: "standing_window",
  standing_focused: "standing_window", relaxed_upright: "standing_window",
};
const STATES = new Set(["idle", "listening", "thinking", "speaking", "greeting"]);
const normPosture = (raw) => {
  const k = String(raw || "at_desk").toLowerCase();
  return POSTURE_BASES[k] ? k : (POSTURE_ALIASES[k] || "at_desk");
};
const setRot = (node, x, y, z, k) => {
  if (!node) return;
  node.rotation.x = lerp(node.rotation.x, x, k);
  node.rotation.y = lerp(node.rotation.y, y, k);
  node.rotation.z = lerp(node.rotation.z, z, k);
};

export class VRMMotionController {
  constructor() {
    this._t = 0; this._state = "idle"; this._posture = "at_desk";
    this._greetTimer = 0; this._reactTimer = 0; this._headTilt = 0; this._mouth = 0;
    this._closeup = false; this._lookAtUser = false; this._roomMode = false; this._portraitMode = false;
    this._clips = new Map(); this._actions = new Map(); this._mixer = null; this._curAction = null; this._curKey = "";
    this._nextGlance = 3.2 + Math.random() * 3.0;
    this._glanceYaw = 0.22; this._glancePitch = -0.06; this._baseHipsY = null;
  }

  registerClip(state, clip) {
    const key = String(state || "").toLowerCase();
    if (!key || !clip) return;
    this._clips.set(key, clip);
    if (this._mixer) this._actions.set(key, this._mixer.clipAction(clip));
  }
  hasCustomClip(state) { return this._clips.has(String(state || "").toLowerCase()); }
  getClip(state) { return this._clips.get(String(state || "").toLowerCase()) || null; }

  async loadVrmaClips(entityId, vrm) {
    if (!vrm?.scene || !entityId) return 0;
    this._mixer = this._mixer || new THREE.AnimationMixer(vrm.scene);
    let wanted = [];
    try {
      const res = await fetch(`/api/entities/${encodeURIComponent(entityId)}/animations`, { cache: "no-store" });
      if (!res.ok) return 0;
      const files = (await res.json())?.animations;
      wanted = Array.isArray(files) ? files.filter((f) => typeof f === "string" && f.toLowerCase().endsWith(".vrma") && KNOWN_VRMA.has(f.slice(0, -5).toLowerCase())) : [];
    } catch (_e) { return 0; }
    if (!wanted.length) return 0;
    let GLTFLoader, VRMAnimationLoaderPlugin, createVRMAnimationClip;
    try {
      const [gMod, aMod] = await Promise.all([import("three/addons/loaders/GLTFLoader.js"), import("@pixiv/three-vrm-animation")]);
      GLTFLoader = gMod.GLTFLoader; VRMAnimationLoaderPlugin = aMod.VRMAnimationLoaderPlugin; createVRMAnimationClip = aMod.createVRMAnimationClip;
    } catch (_e) { return 0; }
    if (!GLTFLoader || !VRMAnimationLoaderPlugin || !createVRMAnimationClip) return 0;
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
    let loaded = 0;
    for (const file of wanted) {
      try {
        const url = `/api/entities/${encodeURIComponent(entityId)}/animations/${encodeURIComponent(file)}`;
        const gltf = await new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject));
        const anim = gltf.userData?.vrmAnimations?.[0];
        const clip = anim ? createVRMAnimationClip(anim, vrm) : null;
        if (clip) { this.registerClip(file.slice(0, -5).toLowerCase(), clip); loaded += 1; }
      } catch (_e) {}
    }
    return loaded;
  }

  _pickClipKey(activeState) {
    const seated = this._posture === "at_desk" || this._posture === "seated_relaxed";
    const cands = this._posture === "walk" ? ["walk"]
      : activeState === "greeting" ? ["wave", "greeting"]
      : activeState === "speaking" ? ["talk", "speaking"]
      : activeState === "thinking" ? ["think", "thinking"]
      : seated ? ["sit", "idle"] : ["idle"];
    return cands.find((k) => this._clips.has(k)) || "";
  }

  setState(next) { const s = String(next || "idle").toLowerCase(); if (s === "greeting") this.triggerGreeting(); else this._state = STATES.has(s) ? s : "idle"; }
  setPosture(next) { this._posture = normPosture(next); }
  setRoomMode(on) { this._roomMode = Boolean(on); }
  setPortraitMode(on) { this._portraitMode = Boolean(on); }
  setHeadTilt(rad) { this._headTilt = clamp(Number(rad) || 0, -0.35, 0.35); }
  setMouthLevel(level) { this._mouth = clamp(Number(level) || 0, 0, 1); }
  setCloseup(on) { this._closeup = Boolean(on); }
  setLookAtUser(on) { this._lookAtUser = Boolean(on); }
  triggerGreeting(durationSec = 1.6) { this._greetTimer = Math.max(0.4, Number(durationSec) || 1.6); this._state = "greeting"; }
  triggerReaction(durationSec = 2.8) { this._reactTimer = Math.max(this._reactTimer, clamp(Number(durationSec) || 2.8, 0.8, 4.5)); }

  update(vrm, dt) {
    const h = vrm?.humanoid;
    if (!h) return;
    const step = clamp(Number(dt) || 0.016, 0.001, 0.08);
    this._t += step;
    if (this._greetTimer > 0 && (this._greetTimer -= step) <= 0) { this._greetTimer = 0; if (this._state === "greeting") this._state = "idle"; }
    if (this._reactTimer > 0) this._reactTimer = Math.max(0, this._reactTimer - step);
    const activeState = this._greetTimer > 0 ? "greeting" : this._state;
    const bone = (n) => h.getNormalizedBoneNode(n);
    const head = bone("head");

    const clipKey = this._pickClipKey(activeState);
    if (clipKey && this._mixer) {
      if (clipKey !== this._curKey) {
        const nextAct = this._actions.get(clipKey) || this._mixer.clipAction(this._clips.get(clipKey));
        this._actions.set(clipKey, nextAct);
        if (this._curAction && this._curAction !== nextAct) this._curAction.fadeOut(CROSSFADE_S);
        nextAct.reset().fadeIn(CROSSFADE_S).play();
        this._curAction = nextAct; this._curKey = clipKey;
      }
      this._mixer.update(step);
      if (head) head.rotation.z = lerp(head.rotation.z, this._headTilt, clamp(step * 6.0, 0.05, 0.4));
      return;
    }
    if (this._curAction) { this._curAction.fadeOut(CROSSFADE_S); this._curAction = null; this._curKey = ""; }
    if (this.hasCustomClip(activeState)) return;

    const base = POSTURE_BASES[this._posture] || POSTURE_BASES.at_desk;
    const t = this._t, breath = Math.sin(t * 1.55), sway = Math.sin(t * 0.58), k = clamp(step * 6.5, 0.05, 0.45);
    const hips = bone("hips"), spine = bone("spine"), chest = bone("chest");
    const lSh = bone("leftShoulder"), rSh = bone("rightShoulder"), lArm = bone("leftUpperArm"), rArm = bone("rightUpperArm");
    const lLow = bone("leftLowerArm"), rLow = bone("rightLowerArm"), lHand = bone("leftHand"), rHand = bone("rightHand");
    const lLeg = bone("leftUpperLeg"), rLeg = bone("rightUpperLeg"), lKnee = bone("leftLowerLeg"), rKnee = bone("rightLowerLeg");
    if (hips && this._baseHipsY === null) this._baseHipsY = hips.position.y;

    const reacting = this._reactTimer > 0, pGain = this._portraitMode ? 1.28 : 1.0;
    if (activeState === "idle" && !this._lookAtUser && !reacting) {
      if (t >= this._nextGlance) {
        const glanceUser = Math.random() < (this._portraitMode ? 0.52 : 0.22);
        this._nextGlance = t + (glanceUser ? 2.1 : 3.6 + Math.random() * 3.8);
        this._glanceYaw = glanceUser ? (Math.random() - 0.5) * 0.08 : (this._portraitMode ? (Math.random() - 0.5) * 0.16 : ((this._posture === "standing_window" ? -0.28 : 0.24) + (Math.random() - 0.5) * 0.16));
        this._glancePitch = glanceUser ? 0.01 : (this._portraitMode ? (Math.random() - 0.5) * 0.05 : ((this._posture === "at_desk" ? -0.10 : -0.02) + (Math.random() - 0.5) * 0.08));
      }
    } else {
      this._glanceYaw = lerp(this._glanceYaw, 0, k); this._glancePitch = lerp(this._glancePitch, 0, k);
    }

    let spineX = base.spineX + breath * 0.012, spineY = sway * (this._portraitMode ? 0.026 : 0.022), spineZ = sway * 0.016;
    let headX = this._glancePitch + breath * (this._portraitMode ? 0.012 : 0.008), headY = this._glanceYaw, headZ = this._headTilt * pGain + Math.sin(t * 0.72) * (this._portraitMode ? 0.022 : 0.014);
    let lShZ = -(base.shoulderDrop + breath * 0.008), rShZ = base.shoulderDrop + breath * 0.008;
    let lArmX = base.armFwd, lArmY = 0.0, lArmZ = -(base.armDrop + breath * 0.012);
    let rArmX = base.armFwd, rArmY = 0.0, rArmZ = base.armDrop + breath * 0.012;
    let lElbow = base.elbowY + Math.sin(t * 0.9) * 0.03, rElbow = base.elbowY + Math.cos(t * 0.9) * 0.03;
    let lHandZ = -(base.handZ + Math.sin(t * 1.1) * 0.015), rHandZ = base.handZ + Math.cos(t * 1.1) * 0.015, hipBob = 0;

    if (activeState === "listening") {
      spineX += 0.045; headX -= 0.03; headZ += 0.075; lElbow += 0.08; rElbow += 0.08;
    } else if (activeState === "thinking") {
      const ponder = Math.sin(t * 1.15), drift = Math.cos(t * 0.78);
      spineX += 0.025 + breath * 0.01; headX -= 0.075 + ponder * 0.022; headY -= 0.085 + drift * 0.04; headZ += 0.115 + ponder * 0.025;
      lArmX = -0.10; rArmX = -0.14; lElbow = 0.22; rElbow = 0.36;
    } else if (activeState === "speaking") {
      const m = this._mouth, cad = Math.sin(t * 4.8), cad2 = Math.cos(t * 3.4), gain = (this._closeup || this._portraitMode) ? 1.3 : 1.0;
      spineX += 0.02 + m * 0.025 + cad * 0.008; headX += m * 0.055 * gain * Math.sin(t * 6.8); headZ += cad2 * 0.04 * gain * (0.35 + m * 0.65);
      lArmX = clamp(lArmX - m * 0.08, -0.18, 0.04); rArmX = clamp(rArmX - m * 0.10, -0.18, 0.04);
      lElbow = 0.18 + m * 0.18 * (0.5 + 0.5 * cad); rElbow = 0.20 + m * 0.20 * (0.5 - 0.5 * cad);
      lHandZ = -0.05 - m * 0.03 * cad2; rHandZ = 0.05 + m * 0.03 * cad;
    } else if (activeState === "greeting") {
      const nod = Math.sin(t * 5.2), wave = Math.sin(t * 7.8);
      spineX += 0.03; headZ += 0.09; headX += 0.04 * Math.max(0, nod);
      rArmX = -0.16; rArmZ = 1.12; rElbow = 0.36 + wave * 0.16; rHandZ = 0.04 + wave * 0.05;
    } else if (reacting) {
      const rPhase = Math.sin(this._reactTimer * 3.4);
      spineX += 0.03; headX += 0.045 * rPhase; headZ += 0.055; lElbow += 0.08; rElbow += 0.10 + 0.05 * Math.max(0, rPhase);
    }

    lArmZ = clamp(lArmZ, -1.28, -1.12); rArmZ = clamp(rArmZ, 1.12, 1.28);
    lArmX = clamp(lArmX, -0.22, 0.22); rArmX = clamp(rArmX, -0.22, 0.22);
    const lLowX = 0, lLowY = clamp(-lElbow, -0.55, -0.06), lLowZ = 0;
    const rLowX = 0, rLowY = clamp(rElbow, 0.06, 0.55), rLowZ = 0;
    lHandZ = clamp(lHandZ, -0.12, 0.12); rHandZ = clamp(rHandZ, -0.12, 0.12);

    if (this._posture === "walk") {
      const stride = Math.sin(t * 5.4); hipBob = Math.abs(stride) * 0.025;
      lArmX = clamp(stride * 0.22, -0.22, 0.22); rArmX = clamp(-stride * 0.22, -0.22, 0.22);
      setRot(lLeg, -stride * 0.42, 0, 0, k); setRot(rLeg, stride * 0.42, 0, 0, k);
      setRot(lKnee, Math.max(0, -Math.cos(t * 5.4)) * 0.55, 0, 0, k); setRot(rKnee, Math.max(0, Math.cos(t * 5.4)) * 0.55, 0, 0, k);
    } else if (this._roomMode && (this._posture === "at_desk" || this._posture === "seated_relaxed")) {
      const rlx = this._posture === "seated_relaxed"; hipBob = rlx ? -0.31 : -0.29;
      setRot(lLeg, rlx ? -1.42 : -1.48, rlx ? 0.06 : 0, 0, k); setRot(rLeg, rlx ? -1.42 : -1.48, rlx ? -0.06 : 0, 0, k);
      setRot(lKnee, rlx ? 1.32 : 1.48, 0, 0, k); setRot(rKnee, rlx ? 1.32 : 1.48, 0, 0, k);
    } else {
      setRot(lLeg, 0, 0, 0, k); setRot(rLeg, 0, 0, 0, k); setRot(lKnee, 0, 0, 0, k); setRot(rKnee, 0, 0, 0, k);
    }

    if (hips && this._baseHipsY !== null) { hips.position.y = lerp(hips.position.y, this._baseHipsY + hipBob, k); hips.rotation.y = lerp(hips.rotation.y, sway * 0.012, k); }
    setRot(spine, spineX, spineY, spineZ, k); setRot(chest, breath * 0.018, 0, 0, k); setRot(head, headX, headY, headZ, k);
    setRot(lSh, 0, 0, clamp(lShZ, -0.08, 0.0), k); setRot(rSh, 0, 0, clamp(rShZ, 0.0, 0.08), k);
    setRot(lArm, lArmX, lArmY, lArmZ, k); setRot(rArm, rArmX, rArmY, rArmZ, k);
    setRot(lLow, lLowX, lLowY, lLowZ, k); setRot(rLow, rLowX, rLowY, rLowZ, k);
    setRot(lHand, 0, 0, lHandZ, k); setRot(rHand, 0, 0, rHandZ, k);
  }
}
