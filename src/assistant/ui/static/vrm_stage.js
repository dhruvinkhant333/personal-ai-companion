// Offline 2D-Anime MToon cel-shaded 3D .vrm stage (Mode A: 2D wallpaper, Mode B: ink-outlined 3D world).
// RTX 3050 6GB guardrails: pixelRatio<=1.5, 30/60 FPS, document.hidden pause, full world dispose.

import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";
import { VRMMotionController } from "./vrm_motion.js";
import { buildStarterAnimeRoom, loadGlbToonWorld, disposeWorld, sampleGroundY, probeObstacle, fogColorForSlot } from "./world_3d.js";

const IDLE_FRAME_MS = 1000 / 30;
const ACTIVE_FRAME_MS = 1000 / 60;
const GAZE_HOLD_MS = 3200;
const WALK_SPEED = 1.1;
const EXPR_KEYS = ["neutral", "happy", "angry", "sad", "relaxed", "surprised", "lookUp", "lookDown", "lookLeft", "lookRight"];
const VRM0_MAP = { happy: "joy", sad: "sorrow", relaxed: "fun", angry: "angry", surprised: "surprised", neutral: "neutral" };
const ROOM_CAM = { camZMul: 4.55, focusRatio: 0.64 };
const CLOSEUP_CAM = { camZMul: 0.90, focusRatio: 0.80 };
const PORTRAIT_CAM = { camZMul: 1.52, focusRatio: 0.76, xOffset: 0.33 };
const PORTRAIT_CLOSE_CAM = { camZMul: 1.08, focusRatio: 0.81, xOffset: 0.33 };
const ANCHOR_ALIAS = { study_desk: "desk", lounge_spot: "bed", lounge: "bed", couch: "bed", sofa: "bed" };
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
function lerpAngle(a, b, t) {
  let d = ((b - a + Math.PI) % (Math.PI * 2)) - Math.PI;
  if (d < -Math.PI) d += Math.PI * 2;
  return a + d * t;
}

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
        mat.shadingToonyFactor = 0.94; mat.shadingShiftFactor = -0.08;
        if ("rimLightingMixFactor" in mat) mat.rimLightingMixFactor = 0.12;
        if ("parametricRimFresnelPowerFactor" in mat) mat.parametricRimFresnelPowerFactor = 8.0;
        if ("parametricRimLiftFactor" in mat) mat.parametricRimLiftFactor = 0.05;
        mat.outlineWidthMode = "worldCoordinates"; mat.outlineWidthFactor = 0.0028;
        if (mat.outlineColor && typeof mat.outlineColor.set === "function") mat.outlineColor.set("#1c1824");
        mat.outlineLightingMixFactor = 0.25;
      } else {
        if ("roughness" in mat) mat.roughness = 1.0;
        if ("metalness" in mat) mat.metalness = 0.0;
      }
      mat.needsUpdate = true;
    }
  });
}

function boostBlend(rawBlend) {
  const out = {}; let maxVal = 0;
  for (const [k, v] of Object.entries(rawBlend || {})) {
    if (typeof v !== "number") continue;
    const c = Math.max(0, Math.min(1, v));
    out[k] = c;
    if (k !== "neutral" && c > maxVal) maxVal = c;
  }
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
    this._entityId = opts.entityId || "aria";
    this._vrmUrl = opts.vrmUrl || "/api/entities/aria/avatar";
    this._exprUrl = opts.exprUrl || "/api/entities/aria/expressions";
    this._renderer = this._scene = this._camera = this._vrm = this._raf = this._lookObj = this._faceFill = this._rimLight = null;
    this._stageMode = "portrait"; this._lastLife = null;
    this._expressions = {};
    this._motion = new VRMMotionController();
    this._curBlend = { neutral: 1.0 }; this._targetBlend = { happy: 0.55, relaxed: 0.35 };
    this._targetTilt = 0.03; this._curTilt = 0;
    this._state = "IDLE"; this._mouthTarget = 0; this._mouthCur = 0;
    this._ax = 0.32; this._ay = 0.72; this._asc = 1.0;
    this._tx = 0.32; this._ty = 0.72; this._tsc = 1.0;
    this._anchorId = ""; this._posture = "at_desk"; this._timeSlot = "night";
    this._viewMode = "room"; this._viewLocked = false; this._idleSince = performance.now();
    this._gazeUserUntil = 0; this._reactionUntil = 0;
    this._modelH = 1.6; this._modelMinY = 0; this._modelCenterX = 0; this._normScale = 1.0;
    this._camZ = 7.3; this._camY = 1.02;
    this._renderMode = "2d"; this._world = null; this._worldKey = ""; this._worldSeq = 0;
    this._anchors3d = []; this._lifeAnchors3d = []; this._snapped3d = false;
    this._pos3d = new THREE.Vector3(-1.52, 0, -0.82); this._dst3d = new THREE.Vector3(-1.52, 0, -0.82);
    this._yaw3d = 0.62; this._dstYaw3d = 0.62; this._walking = false;
    this._defaultCamPos = new THREE.Vector3(-0.15, 1.56, 3.85); this._defaultCamTarget = new THREE.Vector3(0.35, 0.94, -1.05);
    this._roomCamPos = this._defaultCamPos.clone(); this._roomCamTarget = this._defaultCamTarget.clone();
    this._camPos3d = this._defaultCamPos.clone(); this._camLook3d = this._defaultCamTarget.clone();
    this._floorOffset = 0; this._modelScale = 1.0; this._editMode = false; this._drag = null;
    this._followYaw = 0.36; this._followPitch = 0.24; this._followDist = 4.1;
    this._camRay = new THREE.Raycaster(); this._ptrBound = false; this._pinMode = false; this._fogSlot = "";
    this._onPinsCb = null; this._projVec = new THREE.Vector3();
    this._t = 0; this._lastTs = 0; this._lastDraw = 0;
    this._nextBlink = 2.6 + Math.random() * 2.8; this._blinkT = -1; this._doubleBlink = false;
    this._idleYaw = 0; this._idlePitch = 0; this._nextLook = 2.0;
    this._lookTarget = new THREE.Vector3(0, 1.30, 2.2);
    this._disposed = false;
    this._onVis = () => this._syncLoop();
    this._onResize = () => this.resize();
    this._onPtrDown = (e) => this._handlePtrDown(e);
    this._onPtrMove = (e) => this._handlePtrMove(e);
    this._onPtrUp = (e) => this._handlePtrUp(e);
    this._onWheel = (e) => this._handleWheel(e);
    this._onCtx = (e) => { if (this.isModeB()) e.preventDefault(); };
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
    this._camera = new THREE.PerspectiveCamera(24, 16 / 9, 0.05, 45.0);
    const key = new THREE.DirectionalLight(0xfff6eb, 0.62);
    key.position.set(1.0, 1.8, 3.0);
    this._faceFill = new THREE.PointLight(0xffe8d2, 0.25, 4.0);
    this._faceFill.position.set(0, 1.45, 1.6);
    this._rimLight = new THREE.DirectionalLight(0xb8c9ff, 0.44);
    this._rimLight.position.set(-1.6, 1.9, -2.4);
    this._scene.add(new THREE.AmbientLight(0xffffff, 0.94), key, this._faceFill, this._rimLight);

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
    this._normScale = normScale; this._modelH = Math.max(0.5, sz.y);
    this._modelMinY = box.min.y; this._modelCenterX = ctr.x;
    this._camY = this._modelMinY + this._modelH * ROOM_CAM.focusRatio;
    this._camZ = this._modelH * ROOM_CAM.camZMul;

    this._vrm = vrm;
    this._scene.add(vrm.scene);
    if (this._motion.setPortraitMode) this._motion.setPortraitMode(this.isPortrait());
    if (this.isPortrait()) {
      this._camera.fov = 22;
      this._camera.updateProjectionMatrix();
      this._camY = this._modelMinY + this._modelH * PORTRAIT_CAM.focusRatio;
      this._camZ = this._modelH * PORTRAIT_CAM.camZMul;
      this._ax = PORTRAIT_CAM.xOffset;
    }
    this._motion.triggerGreeting(1.6);
    if (this._motion.loadVrmaClips) this._motion.loadVrmaClips(this._entityId, vrm).catch(() => {});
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

  isPortrait() { return this._stageMode === "portrait"; }
  isModeB() { return !this.isPortrait() && (this._renderMode === "3d_starter" || this._renderMode === "3d_glb"); }
  setStageMode(mode) {
    const next = String(mode || "portrait").toLowerCase() === "world" ? "world" : "portrait";
    if (this._stageMode === next) return;
    this._stageMode = next;
    if (this._motion.setPortraitMode) this._motion.setPortraitMode(next === "portrait");
    if (next === "portrait") {
      this._clearWorld();
      if (this._scene) { this._scene.fog = null; this._fogSlot = ""; }
      this.setEditMode(false); this._syncPointerEvents();
      if (this._renderer) this._renderer.setClearColor(0x000000, 0);
      if (this._camera) { this._camera.fov = 22; this._camera.updateProjectionMatrix(); }
      this._motion.setRoomMode(false);
      this._walking = false; this._snapped3d = false; this._worldKey = "portrait";
      if (this._vrm) this._vrm.scene.rotation.y = 0;
    } else if (this._lastLife) {
      this._worldKey = "";
      this._syncWorld(this._lastLife);
    }
  }
  setOnProjectedPins(cb) { this._onPinsCb = typeof cb === "function" ? cb : null; }
  setPinActive(on) { this._pinMode = Boolean(on); this._syncPointerEvents(); }
  _syncPointerEvents() {
    if (!this._canvas) return;
    const interactive = this.isModeB() && !this._pinMode;
    this._canvas.style.pointerEvents = interactive ? "auto" : "none";
    if (interactive && !this._ptrBound) {
      this._ptrBound = true;
      this._canvas.addEventListener("pointerdown", this._onPtrDown);
      window.addEventListener("pointermove", this._onPtrMove);
      window.addEventListener("pointerup", this._onPtrUp);
      this._canvas.addEventListener("wheel", this._onWheel, { passive: false });
      this._canvas.addEventListener("contextmenu", this._onCtx);
    } else if (!interactive && this._ptrBound) {
      this._ptrBound = false; this._drag = null;
      this._canvas.removeEventListener("pointerdown", this._onPtrDown);
      window.removeEventListener("pointermove", this._onPtrMove);
      window.removeEventListener("pointerup", this._onPtrUp);
      this._canvas.removeEventListener("wheel", this._onWheel);
      this._canvas.removeEventListener("contextmenu", this._onCtx);
    }
  }
  setEditMode(on) {
    this._editMode = Boolean(on) && this.isModeB();
    this._drag = null;
    this._syncPointerEvents();
  }
  _handlePtrDown(e) {
    if (!this.isModeB() || this._pinMode) return;
    this._drag = { x: e.clientX, y: e.clientY, moved: 0, btn: e.button, pan: e.button === 2 || e.shiftKey };
  }
  _handlePtrMove(e) {
    if (!this._drag || !this.isModeB()) return;
    const dx = e.clientX - this._drag.x, dy = e.clientY - this._drag.y;
    this._drag.x = e.clientX; this._drag.y = e.clientY;
    this._drag.moved += Math.hypot(dx, dy);
    if (this._drag.moved < 6) return;
    if (this._viewMode === "closeup") this.setViewMode("room");
    if (this._world?.isGlb) {
      this._followYaw -= dx * 0.0065;
      this._followPitch = Math.max(0.06, Math.min(1.15, this._followPitch + dy * 0.0065));
      return;
    }
    if (!this._editMode) {
      this._followYaw -= dx * 0.0065;
      this._followPitch = Math.max(0.06, Math.min(1.15, this._followPitch + dy * 0.0065));
      return;
    }
    const off = this._roomCamPos.clone().sub(this._roomCamTarget);
    if (this._drag.pan) {
      const right = new THREE.Vector3().crossVectors(this._camera.up, off).normalize();
      const up = new THREE.Vector3().crossVectors(off, right).normalize();
      const panScale = Math.max(0.002, off.length() * 0.0018);
      const shift = right.multiplyScalar(dx * panScale).add(up.multiplyScalar(-dy * panScale));
      this._roomCamTarget.add(shift); this._roomCamPos.add(shift);
    } else {
      const sph = new THREE.Spherical().setFromVector3(off);
      sph.theta -= dx * 0.0065;
      sph.phi = Math.max(0.14, Math.min(Math.PI - 0.14, sph.phi - dy * 0.0065));
      this._roomCamPos.copy(this._roomCamTarget).add(new THREE.Vector3().setFromSpherical(sph));
    }
    this._camPos3d.copy(this._roomCamPos); this._camLook3d.copy(this._roomCamTarget);
  }
  _handlePtrUp(e) {
    const drag = this._drag; this._drag = null;
    if (!drag || !this.isModeB() || this._editMode || this._pinMode) return;
    if (drag.btn === 0 && drag.moved < 6 && this._viewMode !== "closeup") {
      const hit = this.pickWorldPoint(e.clientX, e.clientY, true);
      if (hit && Math.hypot(hit.pos[0] - this._pos3d.x, hit.pos[2] - this._pos3d.z) > 0.18) {
        this._dst3d.set(hit.pos[0], hit.pos[1], hit.pos[2]);
        this._posture = "standing_window";
        this._walking = true;
        this._motion.setPosture("walk");
      }
    }
  }
  _handleWheel(e) {
    if (!this.isModeB() || this._pinMode) return;
    e.preventDefault();
    if (this._world?.isGlb || !this._editMode) {
      this._followDist = Math.max(1.4, Math.min(12.0, this._followDist * (1 + Math.sign(e.deltaY) * 0.09)));
      return;
    }
    const off = this._roomCamPos.clone().sub(this._roomCamTarget);
    const sph = new THREE.Spherical().setFromVector3(off);
    sph.radius = Math.max(1.0, Math.min(18.0, sph.radius * (1 + Math.sign(e.deltaY) * 0.09)));
    this._roomCamPos.copy(this._roomCamTarget).add(new THREE.Vector3().setFromSpherical(sph));
    this._camPos3d.copy(this._roomCamPos);
  }
  setFloorOffset(val) {
    const n = Math.max(-2.0, Math.min(2.0, Number(val) || 0));
    this._floorOffset = n;
    if (this._world?.group) this._world.group.position.y = n;
  }
  _applyView3d(v3) {
    const dPos = this._world?.defaultCamPos || [-0.15, 1.56, 3.85];
    const dTgt = this._world?.defaultCamTarget || [0.35, 0.94, -1.05];
    this._defaultCamPos.set(dPos[0], dPos[1], dPos[2]);
    this._defaultCamTarget.set(dTgt[0], dTgt[1], dTgt[2]);
    if (v3 && Array.isArray(v3.cam_pos) && v3.cam_pos.length === 3) this._roomCamPos.set(Number(v3.cam_pos[0]) || 0, Number(v3.cam_pos[1]) || 0, Number(v3.cam_pos[2]) || 0);
    else this._roomCamPos.copy(this._defaultCamPos);
    if (v3 && Array.isArray(v3.cam_target) && v3.cam_target.length === 3) this._roomCamTarget.set(Number(v3.cam_target[0]) || 0, Number(v3.cam_target[1]) || 0, Number(v3.cam_target[2]) || 0);
    else this._roomCamTarget.copy(this._defaultCamTarget);
    if (this._world?.isGlb && v3 && Array.isArray(v3.cam_pos) && Array.isArray(v3.cam_target)) {
      const off = this._roomCamPos.clone().sub(this._roomCamTarget);
      const sph = new THREE.Spherical().setFromVector3(off);
      this._followDist = Math.max(1.4, Math.min(12.0, sph.radius));
      this._followYaw = sph.theta;
      this._followPitch = Math.max(0.06, Math.min(1.15, Math.PI / 2 - sph.phi));
    } else if (this._world?.isGlb) {
      this._followYaw = 0.36; this._followPitch = 0.24; this._followDist = 4.1;
    }
    this._camPos3d.copy(this._roomCamPos); this._camLook3d.copy(this._roomCamTarget);
    this._modelScale = Math.max(0.25, Math.min(4.0, Number(v3?.model_scale ?? 1.0) || 1.0));
    this.setFloorOffset(v3?.floor_offset ?? 0.0);
  }
  getView3dState() {
    const r = (v) => Number(v.toFixed(3));
    if (this._world?.isGlb) {
      const pivot = new THREE.Vector3(this._pos3d.x, this._pos3d.y + 1.25, this._pos3d.z);
      const phi = Math.PI / 2 - this._followPitch;
      const pos = pivot.clone().add(new THREE.Vector3().setFromSphericalCoords(this._followDist, phi, this._followYaw));
      return { cam_pos: [r(pos.x), r(pos.y), r(pos.z)], cam_target: [r(pivot.x), r(pivot.y), r(pivot.z)], floor_offset: r(this._floorOffset), model_scale: r(this._modelScale) };
    }
    return {
      cam_pos: [r(this._roomCamPos.x), r(this._roomCamPos.y), r(this._roomCamPos.z)],
      cam_target: [r(this._roomCamTarget.x), r(this._roomCamTarget.y), r(this._roomCamTarget.z)],
      floor_offset: r(this._floorOffset),
      model_scale: r(this._modelScale),
    };
  }
  resetView3d() { this._applyView3d(null); return this.getView3dState(); }
  pickWorldPoint(clientX, clientY, keepY = false) {
    if (!this.isModeB() || !this._camera || !this._canvas) return null;
    const rect = this._canvas.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - rect.left) / Math.max(1, rect.width)) * 2 - 1, -((clientY - rect.top) / Math.max(1, rect.height)) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, this._camera);
    const targets = this._world?.colliders?.length ? this._world.colliders : (this._world?.walkMeshes?.length ? this._world.walkMeshes : (this._world?.group ? [this._world.group] : []));
    let pt = null;
    if (targets.length) {
      const hits = ray.intersectObjects(targets, true).filter((h) => !h.object?.userData?.isInkOutline);
      const floorHit = hits.find((h) => {
        if (!h.face) return true;
        const n = h.face.normal.clone().transformDirection(h.object.matrixWorld);
        return Math.abs(n.y) > 0.55;
      });
      if (floorHit) pt = floorHit.point.clone();
    }
    if (!pt) {
      const plane = new THREE.Plane(new THREE.Vector3(0, 1, 0), -this._pos3d.y);
      const hit = new THREE.Vector3();
      if (ray.ray.intersectPlane(plane, hit)) pt = hit;
    }
    if (!pt) return null;
    const yaw = Math.atan2(this._camera.position.x - pt.x, this._camera.position.z - pt.z);
    const r = (v) => Number(v.toFixed(3));
    return { pos: [r(pt.x), keepY ? r(pt.y) : 0.0, r(pt.z)], yaw: r(yaw) };
  }
  _emitProjectedPins() {
    if (!this._onPinsCb || !this.isModeB() || !this._camera) return;
    const pool = this._lifeAnchors3d.length ? this._lifeAnchors3d : this._anchors3d;
    const out = [];
    for (const a of pool) {
      const [x, y, z] = Array.isArray(a.pos) ? a.pos : [0, 0, 0];
      this._projVec.set(Number(x) || 0, (Number(y) || 0) + 0.35, Number(z) || 0).project(this._camera);
      const vis = this._projVec.z >= -1 && this._projVec.z <= 1 && Math.abs(this._projVec.x) <= 1.04 && Math.abs(this._projVec.y) <= 1.04;
      out.push({ id: a.id, xPct: (this._projVec.x * 0.5 + 0.5) * 100, yPct: (-this._projVec.y * 0.5 + 0.5) * 100, visible: vis });
    }
    this._onPinsCb(out);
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
      this._gazeUserUntil = performance.now() + GAZE_HOLD_MS;
    } else if (this._state === "THINKING") {
      this.setExpression("thinking", undefined, { react: false });
    } else if (this._state === "IDLE" && this._targetBlend === this._expressions.thinking?.blend) {
      this.setExpression("soft_smile", undefined, { react: false });
    }
  }

  _clearWorld() {
    if (this._world) { disposeWorld(this._world); this._world = null; }
    this._worldKey = "";
    this._anchors3d = [];
  }

  async _syncWorld(life) {
    if (!this._scene || !this._renderer || !this._camera || this._disposed) return;
    this._lastLife = life;
    if (this.isPortrait()) {
      if (this._world || this._worldKey !== "portrait") {
        this._clearWorld();
        this._scene.fog = null; this._fogSlot = "";
        this.setEditMode(false); this._syncPointerEvents();
        this._renderer.setClearColor(0x000000, 0);
        this._camera.fov = 22; this._camera.updateProjectionMatrix();
        this._motion.setRoomMode(false);
        this._walking = false; this._snapped3d = false;
        this._worldKey = "portrait";
        if (this._vrm) this._vrm.scene.rotation.y = 0;
      }
      return;
    }
    const mode = String(life.render_mode || "2d").toLowerCase();
    const glbUrl = life.glb_url || "";
    const wantKey = mode === "3d_glb" && glbUrl ? `glb:${glbUrl}` : (mode === "3d_starter" ? "starter" : "2d");
    this._lifeAnchors3d = Array.isArray(life.anchors_3d) ? life.anchors_3d : [];
    const vKey = life.view_3d ? JSON.stringify(life.view_3d) : "";
    if (wantKey === this._worldKey && this._renderMode === mode) {
      if (this.isModeB() && !this._drag && vKey !== this._view3dKey) {
        this._view3dKey = vKey;
        this._applyView3d(life.view_3d || null);
      }
      return;
    }
    this._view3dKey = vKey;
    const seq = ++this._worldSeq;
    this._renderMode = mode;
    this._worldKey = wantKey;
    if (wantKey === "2d") {
      this._clearWorld();
      this._scene.fog = null; this._fogSlot = "";
      this.setEditMode(false); this._syncPointerEvents();
      this._renderer.setClearColor(0x000000, 0);
      this._camera.fov = 24; this._camera.updateProjectionMatrix();
      this._motion.setRoomMode(false);
      this._walking = false; this._snapped3d = false;
      if (this._vrm) this._vrm.scene.rotation.y = 0;
      return;
    }
    this._renderer.setClearColor(fogColorForSlot(this._timeSlot), 1);
    this._camera.fov = 38; this._camera.updateProjectionMatrix();
    this._motion.setRoomMode(true);
    let built = null;
    try {
      built = wantKey === "starter" ? buildStarterAnimeRoom() : await loadGlbToonWorld(glbUrl);
    } catch (err) {
      console.warn("[World3D] Fallback to starter room:", err);
      built = buildStarterAnimeRoom();
    }
    if (seq !== this._worldSeq || this._disposed) { disposeWorld(built); return; }
    if (this._world) disposeWorld(this._world);
    this._world = built;
    this._anchors3d = built.anchors3d || [];
    this._scene.add(built.group);
    this._fogSlot = this._timeSlot;
    this._scene.fog = built.isGlb ? new THREE.FogExp2(fogColorForSlot(this._timeSlot), built.fogDensity || 0.018) : null;
    this._applyView3d(life.view_3d || null);
    this._snapped3d = false;
    this._applyAnchor3d(this._anchorId, true);
    this._syncPointerEvents();
  }

  _resolveAnchor3d(anchorId) {
    const raw = String(anchorId || "").toLowerCase();
    const alias = ANCHOR_ALIAS[raw] || raw;
    const pool = this._lifeAnchors3d.length ? this._lifeAnchors3d : this._anchors3d;
    if (!pool.length) {
      const sp = this._world?.spawnPoint || [0, 0, 0];
      return { id: "center", pos: sp, yaw: 0.25, posture: "standing_window" };
    }
    return pool.find((a) => a.id === raw || a.id === alias || ANCHOR_ALIAS[a.id] === alias) || pool[0];
  }

  _applyAnchor3d(anchorId, snap = false) {
    if (!this.isModeB()) return;
    const a = this._resolveAnchor3d(anchorId);
    const [x, y, z] = Array.isArray(a.pos) ? a.pos : [0, 0, 0];
    this._dst3d.set(Number(x) || 0, Number(y) || 0, Number(z) || 0);
    this._dstYaw3d = Number(a.yaw) || 0;
    this._posture = String(a.posture || this._posture || "standing_window").toLowerCase();
    if (snap || !this._snapped3d) {
      this._pos3d.copy(this._dst3d);
      this._yaw3d = this._dstYaw3d;
      this._walking = false;
      this._snapped3d = true;
      this._motion.setPosture(this._posture);
    } else if (this._pos3d.distanceTo(this._dst3d) > 0.12) {
      this._walking = true;
      this._motion.setPosture("walk");
    } else {
      this._walking = false;
      this._motion.setPosture(this._posture);
    }
  }

  setLife(life) {
    if (!life || typeof life !== "object") return;
    const changedAnchor = Boolean(life.anchor_id && this._anchorId && life.anchor_id !== this._anchorId);
    if (changedAnchor) {
      this._viewLocked = false;
      this._viewMode = "room";
      if (this._canvas?.parentElement) this._canvas.parentElement.dataset.view = "room";
    }
    if (life.time_slot) this._timeSlot = String(life.time_slot);
    if (life.anchor_id) this._anchorId = String(life.anchor_id);
    if (life.anchor_x !== undefined) this._tx = Math.max(0.10, Math.min(0.85, Number(life.anchor_x) || 0.32));
    if (life.anchor_y !== undefined) this._ty = Math.max(0.20, Math.min(0.95, Number(life.anchor_y) || 0.72));
    if (life.anchor_scale !== undefined) this._tsc = Math.max(0.7, Math.min(1.4, Number(life.anchor_scale) || 1.0));
    if (life.posture) this._posture = String(life.posture).toLowerCase();
    if (life.render_mode !== undefined) this._syncWorld(life);
    if (this.isModeB()) this._applyAnchor3d(this._anchorId, !this._snapped3d);
    else if (life.posture) this._motion.setPosture(this._posture);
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
        const activeCfg = this.isPortrait() ? (this._viewMode === "closeup" ? PORTRAIT_CLOSE_CAM : PORTRAIT_CAM) : (this._viewMode === "closeup" ? CLOSEUP_CAM : ROOM_CAM);
        const tgtZ = this._modelH * activeCfg.camZMul;
        const moving = this._walking || (!this.isPortrait() && Math.abs(this._tx - this._ax) > 0.004) || Math.abs(this._camZ - tgtZ) > 0.02;
        const active = this.isModeB() || this._viewMode === "closeup" || this._state === "SPEAKING" || this._state === "LISTENING" || this._mouthTarget > 0.02 || this._mouthCur > 0.02 || moving || now < this._reactionUntil;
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
    const sk = springK(isClose ? 5.2 : 3.4, dt);
    let worldX = 0;

    if (this.isModeB()) {
      if (this._world && typeof this._world.update === "function") this._world.update(dt, this._t, this._timeSlot);
      if (this._world?.isGlb && this._scene.fog && this._fogSlot !== this._timeSlot) {
        this._fogSlot = this._timeSlot;
        const fc = fogColorForSlot(this._timeSlot);
        this._scene.fog.color.setHex(fc);
        this._renderer.setClearColor(fc, 1);
      }
      if (this._walking) {
        const dx = this._dst3d.x - this._pos3d.x, dz = this._dst3d.z - this._pos3d.z;
        const dist = Math.hypot(dx, dz);
        const speed = this._world?.isGlb ? 1.25 : WALK_SPEED;
        if (dist <= speed * dt + 0.04) {
          this._pos3d.x = this._dst3d.x; this._pos3d.z = this._dst3d.z;
          this._walking = false;
          this._motion.setPosture(this._posture);
        } else {
          const dirX = dx / dist, dirZ = dz / dist;
          if (this._world?.isGlb && probeObstacle(this._world.colliders, this._pos3d, dirX, dirZ, 0.45)) {
            this._walking = false;
            this._motion.setPosture("standing_window");
          } else {
            this._pos3d.x += dirX * speed * dt;
            this._pos3d.z += dirZ * speed * dt;
            this._yaw3d = lerpAngle(this._yaw3d, Math.atan2(dirX, dirZ), springK(7.5, dt));
            if (this._world?.isGlb) {
              const gy = sampleGroundY(this._world.colliders, this._pos3d.x, this._pos3d.y, this._pos3d.z);
              if (gy !== null) this._pos3d.y = lerp(this._pos3d.y, gy, springK(10.0, dt));
            }
          }
        }
      } else {
        this._yaw3d = lerpAngle(this._yaw3d, this._dstYaw3d, springK(4.5, dt));
      }
      vrm.scene.scale.setScalar(this._normScale || 1.0);
      vrm.scene.position.set(this._pos3d.x, this._pos3d.y, this._pos3d.z);
      vrm.scene.rotation.y = this._yaw3d;
      worldX = this._pos3d.x;

      const seated = !this._walking && (this._posture === "at_desk" || this._posture === "seated_relaxed" || this._posture === "seated_alert" || this._posture === "seated_cozy");
      const headH = seated ? 0.96 : 1.32;
      let wantPos, wantLook;
      if (isClose) {
        const fx = Math.sin(this._dstYaw3d), fz = Math.cos(this._dstYaw3d);
        const rx = fz, rz = -fx;
        wantPos = new THREE.Vector3(this._pos3d.x + fx * 1.18 + rx * 0.14, this._pos3d.y + headH + 0.04, this._pos3d.z + fz * 1.18 + rz * 0.14);
        wantLook = new THREE.Vector3(this._pos3d.x + rx * 0.14, this._pos3d.y + headH - 0.05, this._pos3d.z + rz * 0.14);
      } else if (this._world?.isGlb) {
        const phi = Math.PI / 2 - this._followPitch;
        const armDir = new THREE.Vector3().setFromSphericalCoords(1, phi, this._followYaw);
        const right = new THREE.Vector3(Math.cos(this._followYaw), 0, -Math.sin(this._followYaw));
        const pivot = new THREE.Vector3(this._pos3d.x + right.x * 0.24, this._pos3d.y + 1.25, this._pos3d.z + right.z * 0.24);
        let safeDist = this._followDist;
        if (this._world.colliders?.length) {
          this._camRay.set(pivot, armDir); this._camRay.far = this._followDist;
          const hit = this._camRay.intersectObjects(this._world.colliders, false)[0];
          this._camRay.far = Infinity;
          if (hit) safeDist = Math.max(1.1, hit.distance - 0.25);
        }
        wantPos = pivot.clone().addScaledVector(armDir, safeDist);
        wantLook = pivot;
      } else {
        wantPos = this._roomCamPos;
        wantLook = this._roomCamTarget;
      }
      this._camPos3d.lerp(wantPos, this._drag ? 1.0 : sk);
      this._camLook3d.lerp(wantLook, this._drag ? 1.0 : sk);
      this._camera.position.copy(this._camPos3d);
      this._camera.lookAt(this._camLook3d);
      this._emitProjectedPins();
      if (this._faceFill) {
        this._faceFill.position.set(this._pos3d.x + Math.sin(this._yaw3d) * 0.9, this._pos3d.y + headH + 0.15, this._pos3d.z + Math.cos(this._yaw3d) * 0.9);
        this._faceFill.intensity = lerp(this._faceFill.intensity, isClose ? 0.85 : 0.42, sk);
      }
    } else if (this.isPortrait()) {
      const camCfg = isClose ? PORTRAIT_CLOSE_CAM : PORTRAIT_CAM;
      const ak = springK(4.8, dt);
      this._ax = lerp(this._ax, camCfg.xOffset, ak);
      this._camZ = lerp(this._camZ, this._modelH * camCfg.camZMul, sk);
      this._camY = lerp(this._camY, this._modelMinY + this._modelH * camCfg.focusRatio, sk);
      const fovRad = THREE.MathUtils.degToRad(this._camera.fov);
      const visH = 2 * this._camZ * Math.tan(fovRad / 2);
      const visW = visH * this._camera.aspect;
      worldX = (this._ax - 0.5) * visW;
      vrm.scene.position.set(worldX - this._modelCenterX, 0, 0);
      vrm.scene.rotation.y = 0;
      vrm.scene.scale.setScalar(this._normScale || 1.0);
      this._camera.position.set(0, this._camY, this._camZ);
      this._camera.lookAt(0, this._camY - (isClose ? 0.02 : 0.03), 0);
      if (this._faceFill) {
        this._faceFill.position.set(worldX + 0.14, this._camY + 0.10, 1.35);
        this._faceFill.intensity = lerp(this._faceFill.intensity, isClose ? 0.96 : 0.72, sk);
      }
      if (this._rimLight) this._rimLight.intensity = lerp(this._rimLight.intensity, 0.50, sk);
    } else {
      const camCfg = isClose ? CLOSEUP_CAM : ROOM_CAM;
      const ak = springK(4.2, dt);
      this._ax = lerp(this._ax, isClose ? 0.34 : this._tx, ak);
      this._ay = lerp(this._ay, this._ty, ak);
      this._asc = lerp(this._asc, this._tsc, ak);
      this._camZ = lerp(this._camZ, this._modelH * camCfg.camZMul, sk);
      this._camY = lerp(this._camY, this._modelMinY + this._modelH * camCfg.focusRatio, sk);
      const fovRad = THREE.MathUtils.degToRad(this._camera.fov);
      const visH = 2 * this._camZ * Math.tan(fovRad / 2);
      const visW = visH * this._camera.aspect;
      worldX = (this._ax - 0.5) * visW;
      const bottomDrop = isClose ? 0 : (this._camY - visH * 0.5) - this._modelH * 0.22;
      vrm.scene.position.set(worldX - this._modelCenterX, isClose ? 0 : Math.min(0, bottomDrop), 0);
      vrm.scene.rotation.y = 0;
      vrm.scene.scale.setScalar((this._normScale || 1.0) * this._asc);
      this._camera.position.set(0, this._camY, this._camZ);
      this._camera.lookAt(0, this._camY - (isClose ? 0.02 : 0.03), 0);
      if (this._faceFill) {
        this._faceFill.position.set(worldX, this._camY + 0.08, 1.35);
        this._faceFill.intensity = lerp(this._faceFill.intensity, isClose ? 0.92 : 0.32, sk);
      }
      if (this._rimLight) this._rimLight.intensity = lerp(this._rimLight.intensity, 0.24, sk);
    }

    const lookAtUser = this._state !== "THINKING" && (isClose || this.isPortrait() || this._state === "LISTENING" || this._state === "SPEAKING" || performance.now() < this._gazeUserUntil);
    this._curTilt = lerp(this._curTilt, this._targetTilt, springK(6.8, dt));
    this._motion.setHeadTilt(this._curTilt);
    this._motion.setMouthLevel(this._mouthCur);
    if (this._motion.setCloseup) this._motion.setCloseup(isClose);
    if (this._motion.setLookAtUser) this._motion.setLookAtUser(lookAtUser);
    this._motion.update(vrm, dt);

    if (this._lookObj) {
      if (this._state === "THINKING") {
        this._idleYaw = lerp(this._idleYaw, -0.32 + Math.sin(this._t * 0.9) * 0.10, springK(4.2, dt));
        this._idlePitch = lerp(this._idlePitch, 0.20 + Math.cos(this._t * 0.7) * 0.05, springK(4.2, dt));
      } else if (lookAtUser) {
        const dartX = this._state === "SPEAKING" ? Math.sin(this._t * 1.9) * 0.06 : Math.sin(this._t * 0.65) * 0.03;
        const dartY = this._state === "SPEAKING" ? 0.02 + Math.cos(this._t * 2.4) * 0.025 : 0.02;
        this._idleYaw = lerp(this._idleYaw, dartX, springK(5.2, dt));
        this._idlePitch = lerp(this._idlePitch, dartY, springK(5.2, dt));
      } else if (this._t >= this._nextLook) {
        const act = ACTIVITY_GAZE[this._anchorId] || { yaw: 0.38, pitch: -0.14 };
        const briefUserGlance = Math.random() < 0.22;
        this._nextLook = this._t + (briefUserGlance ? 1.8 : 3.6 + Math.random() * 3.8);
        this._idleYaw = briefUserGlance ? (Math.random() - 0.5) * 0.18 : act.yaw + (Math.random() - 0.5) * 0.28;
        this._idlePitch = briefUserGlance ? 0.02 : act.pitch + (Math.random() - 0.5) * 0.12;
      }
      if (this.isModeB()) {
        this._lookTarget.set(this._camera.position.x + this._idleYaw, this._camera.position.y + this._idlePitch - 0.2, this._camera.position.z);
      } else {
        this._lookTarget.set(worldX + this._idleYaw, this._camY + this._idlePitch, this._camZ + 0.5);
      }
      this._lookObj.position.lerp(this._lookTarget, springK(3.2, dt));
    }

    const em = vrm.expressionManager;
    if (em) {
      const rate = this._mouthTarget > this._mouthCur ? 0.62 : 0.30;
      this._mouthCur = lerp(this._mouthCur, this._mouthTarget, rate);
      if (this._mouthTarget === 0 && this._mouthCur < 0.02) this._mouthCur = 0;
      const m = this._mouthCur > 0 ? Math.pow(this._mouthCur, 0.65) : 0;
      const ek = springK(9.0, dt);
      for (const name of EXPR_KEYS) {
        let tgt = Number(this._targetBlend[name] || 0);
        const vocalGain = this.isPortrait() ? 1.45 : 1.0;
        if (this._state === "THINKING" && name === "lookUp") tgt = Math.max(tgt, 0.28 + Math.sin(this._t * 1.1) * 0.06);
        if (this._state === "THINKING" && name === "surprised") tgt = Math.max(tgt, 0.12);
        if (m > 0.12 && name === "happy") tgt = Math.min(0.92, tgt + m * 0.16 * vocalGain);
        if (m > 0.28 && name === "surprised") tgt = Math.min(0.74, tgt + (m - 0.26) * 0.30 * vocalGain);
        this._curBlend[name] = lerp(Number(this._curBlend[name] || 0), tgt, ek);
        this._setExprCompat(em, name, this._curBlend[name]);
      }
      let blinkVal = Number(this._targetBlend.blink || 0);
      if (this._t >= this._nextBlink && this._blinkT < 0) {
        this._blinkT = 0; this._doubleBlink = Math.random() < 0.22;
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
    this._renderMode = "2d"; this._editMode = false; this._pinMode = false; this._syncPointerEvents();
    window.removeEventListener("resize", this._onResize);
    document.removeEventListener("visibilitychange", this._onVis);
    this._clearWorld();
    if (this._renderer) { this._renderer.dispose(); this._renderer = null; }
    this._scene = this._camera = this._vrm = this._faceFill = null;
  }
}
