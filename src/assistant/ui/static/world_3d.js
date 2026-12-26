// Mode B: Interactive 2D ink-outlined 3D worlds (starter anime bedroom + universal .glb toonizer).
// RTX 3050 6GB guardrails: zero shadow maps, 1024px texture cap, 25k-tri outline guard, full dispose.

import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";

const INK_COLOR = 0x1c1824;
const MAX_TEX_DIM = 1024;
const MAX_OUTLINE_TRIS = 25000;

export const STARTER_ANCHORS_3D = [
  { id: "desk", label: "Study Desk", pos: [-1.52, 0.0, -0.82], yaw: 0.62, posture: "at_desk" },
  { id: "window", label: "Window", pos: [-0.08, 0.0, -1.72], yaw: 0.25, posture: "standing_window" },
  { id: "bed", label: "Bed", pos: [0.58, 0.0, -0.95], yaw: -0.58, posture: "seated_relaxed" },
];

const SKY_PALETTES = {
  early_morning: { top: 0x4e6fa8, bot: 0xf6bd92, orb: 0xffe4b8, cloud: 0xfff0df, lamp: 0.45 },
  morning:       { top: 0x5a9bd8, bot: 0xd8edff, orb: 0xfffbe8, cloud: 0xffffff, lamp: 0.08 },
  afternoon:     { top: 0x4c8ec9, bot: 0xffe8c2, orb: 0xfff3cf, cloud: 0xfffaf0, lamp: 0.12 },
  evening:       { top: 0x3d3f74, bot: 0xf29b64, orb: 0xffd09a, cloud: 0xf9ccb0, lamp: 0.85 },
  night:         { top: 0x0b1530, bot: 0x224075, orb: 0xeef2ff, cloud: 0x556f99, lamp: 1.0 },
  late_night:    { top: 0x060a18, bot: 0x14264a, orb: 0xdce6fa, cloud: 0x3b4d70, lamp: 0.92 },
};

let _sharedGrad = null;
function getToonGradient() {
  if (_sharedGrad) return _sharedGrad;
  const tex = new THREE.DataTexture(new Uint8Array([92, 92, 92, 255, 178, 178, 178, 255, 255, 255, 255, 255]), 3, 1, THREE.RGBAFormat);
  tex.minFilter = tex.magFilter = THREE.NearestFilter;
  tex.generateMipmaps = false;
  tex.needsUpdate = true;
  tex.userData.__sharedToonGrad = true;
  return (_sharedGrad = tex);
}
const getInkMat = () => new THREE.LineBasicMaterial({ color: INK_COLOR, transparent: true, opacity: 0.72 });
function triCount(g) {
  if (!g) return Infinity;
  return g.index ? g.index.count / 3 : (g.attributes?.position ? g.attributes.position.count / 3 : Infinity);
}
function addInkOutline(mesh, threshold = 22, inkMat = null) {
  if (!mesh?.isMesh || !mesh.geometry || triCount(mesh.geometry) > MAX_OUTLINE_TRIS) return null;
  const lines = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry, threshold), inkMat || getInkMat());
  lines.userData.isInkOutline = true;
  lines.raycast = () => {};
  mesh.add(lines);
  return lines;
}
function makeToonBox(w, h, d, color, opts = {}) {
  const mat = new THREE.MeshToonMaterial({ color, gradientMap: getToonGradient(), emissive: opts.emissive || 0x000000, emissiveIntensity: opts.emissiveIntensity || 0 });
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
  if (opts.outline !== false) addInkOutline(mesh, 22, opts.inkMat);
  return mesh;
}
function downscaleTextureIfNeeded(tex) {
  if (!tex || !tex.image || tex.userData?.__sharedToonGrad || typeof document === "undefined") return tex;
  const w = Number(tex.image.width || tex.image.videoWidth || 0), h = Number(tex.image.height || tex.image.videoHeight || 0);
  if (w <= 0 || h <= 0 || (w <= MAX_TEX_DIM && h <= MAX_TEX_DIM)) return tex;
  const scale = MAX_TEX_DIM / Math.max(w, h);
  const nw = Math.max(1, Math.round(w * scale)), nh = Math.max(1, Math.round(h * scale));
  try {
    const cv = document.createElement("canvas");
    cv.width = nw; cv.height = nh;
    const ctx = cv.getContext("2d");
    if (!ctx) return tex;
    ctx.drawImage(tex.image, 0, 0, nw, nh);
    tex.image = cv; tex.needsUpdate = true;
  } catch (_e) {}
  return tex;
}
function paintSky(cv, tex, topHex, botHex) {
  const ctx = cv.getContext("2d");
  if (!ctx) return;
  const g = ctx.createLinearGradient(0, 0, 0, cv.height);
  g.addColorStop(0, "#" + topHex.toString(16).padStart(6, "0"));
  g.addColorStop(1, "#" + botHex.toString(16).padStart(6, "0"));
  ctx.fillStyle = g; ctx.fillRect(0, 0, cv.width, cv.height);
  tex.needsUpdate = true;
}

export function buildStarterAnimeRoom() {
  const group = new THREE.Group();
  group.name = "starter_anime_room";
  const inkMat = getInkMat();
  const addAt = (obj, x, y, z, rx = 0, ry = 0, rz = 0) => {
    obj.position.set(x, y, z);
    if (rx || ry || rz) obj.rotation.set(rx, ry, rz);
    group.add(obj);
    return obj;
  };
  const box = (w, h, d, col, x, y, z, rx = 0, ry = 0, rz = 0) => addAt(makeToonBox(w, h, d, col, { inkMat }), x, y, z, rx, ry, rz);

  // Floor (y=0), plank accent lines, circular rug
  addAt(new THREE.Mesh(new THREE.PlaneGeometry(6.0, 5.4), new THREE.MeshToonMaterial({ color: 0x8d6e58, gradientMap: getToonGradient(), side: THREE.DoubleSide })), 0, 0, -0.1, -Math.PI / 2);
  const pMat = new THREE.MeshBasicMaterial({ color: 0x5c4637, transparent: true, opacity: 0.45 });
  const pGeom = new THREE.BoxGeometry(5.8, 0.004, 0.012);
  for (let i = -4; i <= 4; i++) addAt(new THREE.Mesh(pGeom, pMat), 0, 0.002, i * 0.55 - 0.1);
  addAt(new THREE.Mesh(new THREE.CircleGeometry(1.05, 32), new THREE.MeshToonMaterial({ color: 0xd9c3b0, gradientMap: getToonGradient() })), -0.32, 0.006, -0.58, -Math.PI / 2);
  addAt(new THREE.Mesh(new THREE.RingGeometry(0.95, 1.05, 32), new THREE.MeshBasicMaterial({ color: 0xb08972, side: THREE.DoubleSide })), -0.32, 0.007, -0.58, -Math.PI / 2);

  // Walls framed around large center window (x in [-1.1, 1.1], y in [0.82, 2.27])
  const wall = 0xefe2d4, trim = 0x6f5343;
  box(1.9, 3.0, 0.14, wall, -2.05, 1.5, -2.47); box(1.9, 3.0, 0.14, wall, 2.05, 1.5, -2.47);
  box(2.2, 0.82, 0.14, wall, 0, 0.41, -2.47);   box(2.2, 0.73, 0.14, wall, 0, 2.635, -2.47);
  box(0.14, 3.0, 5.4, 0xe6d6c6, -2.87, 1.5, -0.1); box(0.14, 3.0, 5.4, 0xe6d6c6, 2.87, 1.5, -0.1);
  box(5.8, 0.12, 0.08, trim, 0, 0.06, -2.37); box(0.08, 0.12, 5.2, trim, -2.77, 0.06, -0.1);

  // Window frame, sill, mullions & curtain rod
  box(2.42, 0.07, 0.24, 0xcab09a, 0, 0.82, -2.38); box(2.32, 0.06, 0.16, trim, 0, 2.27, -2.42);
  box(0.06, 1.48, 0.16, trim, -1.10, 1.55, -2.42); box(0.06, 1.48, 0.16, trim, 1.10, 1.55, -2.42);
  box(0.04, 1.45, 0.08, trim, 0, 1.55, -2.43);     box(2.2, 0.04, 0.08, trim, 0, 1.62, -2.43);
  addAt(new THREE.Mesh(new THREE.CylinderGeometry(0.022, 0.022, 2.85, 8), new THREE.MeshToonMaterial({ color: trim, gradientMap: getToonGradient() })), 0, 2.38, -2.28, 0, 0, Math.PI / 2);

  // 3D Sky Backdrop + Orb + Drifting Stylized Clouds
  const skyCv = document.createElement("canvas"); skyCv.width = 16; skyCv.height = 128;
  const skyTex = new THREE.CanvasTexture(skyCv); skyTex.colorSpace = THREE.SRGBColorSpace;
  addAt(new THREE.Mesh(new THREE.PlaneGeometry(5.6, 3.6), new THREE.MeshBasicMaterial({ map: skyTex, depthWrite: false })), 0, 1.65, -3.55);
  const orbMat = new THREE.MeshBasicMaterial({ color: 0xeef2ff });
  addAt(new THREE.Mesh(new THREE.CircleGeometry(0.22, 20), orbMat), 0.52, 1.92, -3.45);
  const cloudMat = new THREE.MeshBasicMaterial({ color: 0x556f99, transparent: true, opacity: 0.78 });
  const clouds = [[-1.1, 1.72, -3.22, 0.11, 1.0], [0.25, 1.48, -3.14, 0.08, 1.25], [1.3, 1.88, -3.28, 0.06, 0.85]].map(([x, y, z, s, w]) => {
    const g = new THREE.Group();
    const p1 = new THREE.Mesh(new THREE.SphereGeometry(0.18 * w, 10, 8), cloudMat);
    const p2 = new THREE.Mesh(new THREE.SphereGeometry(0.13 * w, 10, 8), cloudMat); p2.position.set(-0.17 * w, -0.04, 0);
    const p3 = new THREE.Mesh(new THREE.SphereGeometry(0.12 * w, 10, 8), cloudMat); p3.position.set(0.17 * w, -0.03, 0);
    g.scale.set(1.3, 0.62, 0.35); g.add(p1, p2, p3); addAt(g, x, y, z);
    return { g, baseX: x, speed: s };
  });

  // Wind-Swaying 3D Curtains synced to Aria's SpringBone windX = Math.sin(t * 0.9)
  const curtainMat = new THREE.MeshToonMaterial({ color: 0xf7eee6, gradientMap: getToonGradient(), side: THREE.DoubleSide, transparent: true, opacity: 0.92 });
  const curtains = [[-1.12, -1], [1.12, 1]].map(([x, sideSign]) => {
    const geom = new THREE.PlaneGeometry(0.56, 1.82, 6, 12);
    const basePos = new Float32Array(geom.attributes.position.array);
    addAt(new THREE.Mesh(geom, curtainMat), x, 1.47, -2.24);
    return { geom, basePos, sideSign };
  });

  // Study Desk + Laptop + Mug + Desk Lamp (warm glow at evening/night)
  box(0.72, 0.05, 1.38, 0x9b704e, -2.30, 0.72, -0.82);
  for (const [lx, lz] of [[-2.60, -1.44], [-2.00, -1.44], [-2.60, -0.20], [-2.00, -0.20]]) box(0.05, 0.70, 0.05, 0x6f4e37, lx, 0.35, lz);
  box(0.32, 0.025, 0.42, 0x3b4252, -2.22, 0.758, -0.78);
  box(0.02, 0.24, 0.40, 0x4c566a, -2.38, 0.87, -0.78, 0, 0, -0.18);
  box(0.11, 0.10, 0.11, 0xf2d0b6, -2.14, 0.795, -0.34);
  box(0.15, 0.03, 0.15, 0x4b4656, -2.34, 0.76, -1.28);
  box(0.03, 0.34, 0.03, 0x4b4656, -2.34, 0.94, -1.28);
  const lampShadeMat = new THREE.MeshToonMaterial({ color: 0xffe4b5, gradientMap: getToonGradient(), emissive: 0xffb35c, emissiveIntensity: 0.9, side: THREE.DoubleSide });
  const lampShade = new THREE.Mesh(new THREE.ConeGeometry(0.13, 0.17, 14, 1, true), lampShadeMat);
  addInkOutline(lampShade, 25, inkMat); addAt(lampShade, -2.27, 1.12, -1.24, 0, 0, -0.35);
  const lampLight = addAt(new THREE.PointLight(0xffcb88, 0.85, 3.8), -2.12, 1.05, -1.16);

  // Desk Chair (seat y=0.44 matching desk anchor [-1.52, 0, -0.82], yaw=0.62)
  const chair = new THREE.Group();
  for (const [w, h, d, col, y, z] of [[0.46, 0.06, 0.44, 0x627a96, 0.41, 0], [0.44, 0.46, 0.06, 0x526780, 0.67, -0.20], [0.06, 0.34, 0.06, 0x3b3845, 0.21, 0], [0.44, 0.04, 0.44, 0x3b3845, 0.03, 0]]) {
    const m = makeToonBox(w, h, d, col, { inkMat }); m.position.set(0, y, z); chair.add(m);
  }
  addAt(chair, -1.52, 0, -0.82, 0, 0.62, 0);

  // Bookshelf + Cozy Bed (mattress top y=0.42)
  box(0.84, 1.65, 0.34, 0x866146, -1.96, 0.825, -2.20);
  const bookCols = [0xc96b6b, 0x6c90b8, 0xd8a85c, 0x6ca080, 0x9b7bb8];
  for (let r = 0; r < 3; r++) {
    box(0.76, 0.04, 0.30, 0x6b4b35, -1.96, 0.42 + r * 0.42, -2.18);
    for (let b = 0; b < 5; b++) {
      const bh = 0.20 + ((r + b) % 3) * 0.03;
      box(0.09, bh, 0.20, bookCols[(r * 2 + b) % bookCols.length], -2.22 + b * 0.12, 0.56 + r * 0.42 - (0.24 - bh) * 0.5, -2.17);
    }
  }
  box(1.22, 0.22, 1.92, 0x7d5840, 1.12, 0.11, -1.28);
  box(1.24, 0.78, 0.10, 0x6d4a34, 1.12, 0.46, -2.24);
  box(1.16, 0.20, 1.84, 0xf2ece6, 1.12, 0.32, -1.28);
  box(1.18, 0.14, 1.12, 0x7d97b8, 1.12, 0.39, -0.92);
  box(0.76, 0.13, 0.40, 0xfff5ec, 1.12, 0.48, -1.96);

  let lastSlot = "";
  const update = (_dt, t, timeSlot = "night") => {
    const slot = SKY_PALETTES[timeSlot] ? timeSlot : "night";
    if (slot !== lastSlot) {
      lastSlot = slot;
      const p = SKY_PALETTES[slot];
      paintSky(skyCv, skyTex, p.top, p.bot);
      orbMat.color.setHex(p.orb); cloudMat.color.setHex(p.cloud);
      lampShadeMat.emissiveIntensity = p.lamp * 1.1; lampLight.intensity = p.lamp * 0.95;
    }
    for (const c of clouds) c.g.position.x = ((c.baseX + 2.4 + t * c.speed) % 4.8) - 2.4;
    const breeze = Math.sin(t * 0.9);
    for (const ct of curtains) {
      const pos = ct.geom.attributes.position, arr = ct.basePos;
      for (let i = 0; i < pos.count; i++) {
        const bx = arr[i * 3], by = arr[i * 3 + 1], bz = arr[i * 3 + 2];
        const hang = Math.max(0, Math.min(1, (0.91 - by) / 1.82));
        pos.setXYZ(i, bx + breeze * 0.09 * hang * hang, by, bz + Math.abs(breeze) * 0.07 * hang + Math.sin(t * 1.6 + by * 2.4 + ct.sideSign) * 0.025 * hang);
      }
      pos.needsUpdate = true;
    }
  };
  update(0, 0, "night");
  return {
    group, anchors3d: STARTER_ANCHORS_3D, update,
    defaultCamPos: [-0.15, 1.56, 3.85], defaultCamTarget: [0.35, 0.94, -1.05],
    walkMeshes: group.children.filter((c) => c.isMesh),
    dispose: () => disposeWorld(group),
  };
}

function toonizeMaterial(mat, grad) {
  if (!mat) return new THREE.MeshToonMaterial({ color: 0xcccccc, gradientMap: grad });
  return new THREE.MeshToonMaterial({
    color: mat.color ? mat.color.clone() : new THREE.Color(0xffffff),
    map: downscaleTextureIfNeeded(mat.map || null),
    gradientMap: grad,
    transparent: Boolean(mat.transparent),
    opacity: typeof mat.opacity === "number" ? mat.opacity : 1.0,
    side: mat.side ?? THREE.FrontSide,
    alphaTest: mat.alphaTest || 0,
    emissive: mat.emissive ? mat.emissive.clone() : new THREE.Color(0x000000),
    emissiveIntensity: mat.emissiveMap ? 0.5 : (mat.emissiveIntensity || 0),
    emissiveMap: downscaleTextureIfNeeded(mat.emissiveMap || null),
  });
}

const SKY_NAME_RE = /(?:sky|dome|sphere_bg|backdrop|outer|clouds?)/i;

function computeInteriorBox(root) {
  const items = [], tmpBox = new THREE.Box3(), tmpSz = new THREE.Vector3();
  root.traverse((obj) => {
    if (!obj.isMesh || !obj.geometry || obj.userData?.isInkOutline || SKY_NAME_RE.test(obj.name || "") || SKY_NAME_RE.test(obj.parent?.name || "")) return;
    tmpBox.setFromObject(obj);
    if (tmpBox.isEmpty()) return;
    tmpBox.getSize(tmpSz);
    const span = Math.max(tmpSz.x, tmpSz.y, tmpSz.z);
    if (Number.isFinite(span) && span > 0.01) items.push({ obj, box: tmpBox.clone(), span });
  });
  if (!items.length) return { box: new THREE.Box3().setFromObject(root), walkMeshes: [] };
  const sorted = items.map((i) => i.span).sort((a, b) => a - b);
  const median = sorted[Math.floor(sorted.length / 2)];
  const use = (items.length >= 3 ? items.filter((i) => i.span <= median * 4.0) : items) || items;
  const kept = use.length ? use : items;
  const out = new THREE.Box3();
  for (const it of kept) out.union(it.box);
  return { box: out, walkMeshes: kept.map((it) => it.obj) };
}

function detectWalkableFloorY(walkMeshes, box) {
  if (!walkMeshes.length || box.isEmpty()) return box.min.y;
  const ray = new THREE.Raycaster(), origin = new THREE.Vector3(), down = new THREE.Vector3(0, -1, 0);
  const nrmMat = new THREE.Matrix3(), wn = new THREE.Vector3();
  const h = Math.max(0.5, box.max.y - box.min.y), startY = box.max.y + 0.5;
  const minY = box.min.y - 0.15, maxY = box.min.y + h * 0.55;
  const r = Math.min(0.65, Math.max(0.25, Math.min(box.max.x - box.min.x, box.max.z - box.min.z) * 0.15));
  const hitsY = [];
  for (const [px, pz] of [[0, 0], [r, 0], [-r, 0], [0, r], [0, -r]]) {
    ray.set(origin.set(px, startY, pz), down);
    for (const hit of ray.intersectObjects(walkMeshes, false)) {
      if (hit.point.y < minY || hit.point.y > maxY) continue;
      if (hit.face) { nrmMat.getNormalMatrix(hit.object.matrixWorld); if (Math.abs(wn.copy(hit.face.normal).applyMatrix3(nrmMat).normalize().y) < 0.45) continue; }
      hitsY.push(hit.point.y); break;
    }
  }
  return hitsY.length ? hitsY.sort((a, b) => a - b)[Math.floor(hitsY.length / 2)] : box.min.y;
}

export async function loadGlbToonWorld(url) {
  const loader = new GLTFLoader();
  const gltf = await new Promise((resolve, reject) => loader.load(url, resolve, undefined, reject));
  const root = gltf.scene || new THREE.Group();
  root.updateMatrixWorld(true);
  const { box: rawBox, walkMeshes } = computeInteriorBox(root);
  const sz = new THREE.Vector3(), ctr = new THREE.Vector3();
  rawBox.getSize(sz); rawBox.getCenter(ctr);
  const span = Math.max(sz.x, sz.z, 0.001);
  const baseScale = (span < 3.2 || span > 7.5) ? (5.0 / span) : 1.0;
  root.scale.setScalar(baseScale);
  root.position.set(-ctr.x * baseScale, -rawBox.min.y * baseScale, -ctr.z * baseScale);
  root.updateMatrixWorld(true);
  const scaledBox = computeInteriorBox(root).box;
  const floorY = detectWalkableFloorY(walkMeshes, scaledBox);
  root.position.y -= floorY;
  root.updateMatrixWorld(true);

  const grad = getToonGradient(), inkMat = getInkMat(), matCache = new Map();
  root.traverse((obj) => {
    if (!obj.isMesh || !obj.material) return;
    obj.castShadow = obj.receiveShadow = false;
    const conv = (m) => matCache.has(m) ? matCache.get(m) : (matCache.set(m, toonizeMaterial(m, grad)), matCache.get(m));
    obj.material = Array.isArray(obj.material) ? obj.material.map(conv) : conv(obj.material);
    addInkOutline(obj, 22, inkMat);
  });
  for (const old of matCache.keys()) if (old && typeof old.dispose === "function") old.dispose();
  const { box: finalBox } = computeInteriorBox(root);
  const finalSz = new THREE.Vector3(); finalBox.getSize(finalSz);
  const group = new THREE.Group(); group.name = "glb_toon_world"; group.add(root);
  return {
    group, anchors3d: [], update: () => {}, walkMeshes,
    defaultCamPos: [0.0, Number(Math.min(2.15, Math.max(1.35, finalSz.y * 0.48)).toFixed(2)), Number(Math.max(2.6, Math.min(4.8, Math.max(finalSz.x, finalSz.z, 3.0) * 0.68)).toFixed(2))],
    defaultCamTarget: [0.35, 1.0, 0.0],
    dispose: () => disposeWorld(group),
  };
}

export function disposeWorld(target) {
  const root = target?.group || target;
  if (!root || typeof root.traverse !== "function") return;
  const dTex = new Set(), dMat = new Set(), dGeom = new Set();
  root.traverse((obj) => {
    if (obj.geometry && !dGeom.has(obj.geometry)) { dGeom.add(obj.geometry); obj.geometry.dispose(); }
    const mats = obj.material ? (Array.isArray(obj.material) ? obj.material : [obj.material]) : [];
    for (const m of mats) {
      if (!m || dMat.has(m)) continue;
      dMat.add(m);
      for (const k of ["map", "emissiveMap", "normalMap", "alphaMap", "roughnessMap", "metalnessMap", "aoMap", "bumpMap"]) {
        if (m[k] && !m[k].userData?.__sharedToonGrad && !dTex.has(m[k])) { dTex.add(m[k]); m[k].dispose(); }
      }
      m.dispose();
    }
  });
  if (root.parent) root.parent.remove(root);
}
