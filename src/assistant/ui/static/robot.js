// Holographic Energy Core stage using locally vendored Three.js.
// Falls back cleanly to a matching animated 2D Canvas orb if unavailable.

const PALETTES = {
  midnight: { core: 0x22d3ee, accent: 0x818cf8, amber: 0xf59e0b, cssCore: "#22d3ee", cssAccent: "#818cf8", cssAmber: "#f59e0b" },
  warm:     { core: 0xf59e0b, accent: 0x2dd4bf, amber: 0xfbbf24, cssCore: "#f59e0b", cssAccent: "#2dd4bf", cssAmber: "#fbbf24" },
};

export class HolographicCore {
  constructor(canvas, container) {
    this.canvas = canvas;
    this.container = container || canvas.parentElement;
    this.state = "IDLE";
    this.theme = "midnight";
    this.mode = "2d";
    this._t = 0;
    this._last = performance.now();
    this._active = true;
    this._init();
  }

  setState(next) { this.state = next || "IDLE"; }
  setTheme(next) { this.theme = next === "warm" ? "warm" : "midnight"; }
  setVisible(on) { this._active = Boolean(on); }

  async _init() {
    try {
      const THREE = await import("/static/vendor/three.module.min.js");
      this._initThree(THREE);
      this.mode = "3d";
    } catch (_err) {
      this._init2D();
      this.mode = "2d";
    }
    this._observeResize();
    this._loop(performance.now());
  }

  _observeResize() {
    this._resize();
    if (typeof ResizeObserver !== "undefined") {
      this._ro = new ResizeObserver(() => this._resize());
      this._ro.observe(this.container);
    }
    window.addEventListener("resize", () => this._resize());
  }

  _resize() {
    const rect = this.container.getBoundingClientRect();
    const w = Math.max(1, Math.floor(rect.width));
    const h = Math.max(1, Math.floor(rect.height));
    if (this._three) {
      const { renderer, camera } = this._three;
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    } else if (this._ctx) {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.canvas.width = Math.max(1, Math.floor(w * dpr));
      this.canvas.height = Math.max(1, Math.floor(h * dpr));
      this._dpr = dpr;
    }
  }

  _initThree(THREE) {
    const renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(36, 1, 0.1, 40);
    camera.position.set(0, 0, 5.4);

    const group = new THREE.Group();
    scene.add(group);

    // Luminous translucent inner core sphere
    const coreMat = new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.72 });
    const core = new THREE.Mesh(new THREE.SphereGeometry(0.62, 36, 36), coreMat);
    group.add(core);

    // Soft glass shell
    const shellMat = new THREE.MeshBasicMaterial({ color: 0x818cf8, transparent: true, opacity: 0.16, wireframe: true });
    const shell = new THREE.Mesh(new THREE.IcosahedronGeometry(0.96, 1), shellMat);
    group.add(shell);

    // Subtle outer halo aura
    const auraMat = new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.12 });
    const aura = new THREE.Mesh(new THREE.SphereGeometry(1.18, 28, 28), auraMat);
    group.add(aura);

    // Fine orbiting rings
    const ringMat1 = new THREE.MeshBasicMaterial({ color: 0x22d3ee, transparent: true, opacity: 0.58 });
    const ring1 = new THREE.Mesh(new THREE.TorusGeometry(1.38, 0.016, 12, 96), ringMat1);
    ring1.rotation.x = Math.PI / 2.35;
    group.add(ring1);

    const ringMat2 = new THREE.MeshBasicMaterial({ color: 0x818cf8, transparent: true, opacity: 0.42 });
    const ring2 = new THREE.Mesh(new THREE.TorusGeometry(1.58, 0.012, 12, 96), ringMat2);
    ring2.rotation.set(Math.PI / 3, Math.PI / 5, 0);
    group.add(ring2);

    // Orbiting particle halo
    const count = 90;
    const pos = new Float32Array(count * 3);
    for (let i = 0; i < count; i++) {
      const theta = (i / count) * Math.PI * 2;
      const phi = Math.acos(2 * ((i * 0.6180339) % 1) - 1);
      const r = 1.66 + (i % 5) * 0.05;
      pos[i * 3] = r * Math.sin(phi) * Math.cos(theta);
      pos[i * 3 + 1] = r * Math.cos(phi) * 0.7;
      pos[i * 3 + 2] = r * Math.sin(phi) * Math.sin(theta);
    }
    const pGeo = new THREE.BufferGeometry();
    pGeo.setAttribute("position", new THREE.BufferAttribute(pos, 3));
    const pMat = new THREE.PointsMaterial({ color: 0x22d3ee, size: 0.038, transparent: true, opacity: 0.75 });
    const particles = new THREE.Points(pGeo, pMat);
    group.add(particles);

    this._three = { renderer, scene, camera, group, core, coreMat, shell, shellMat, aura, auraMat, ring1, ringMat1, ring2, ringMat2, particles, pMat };
  }

  _init2D() {
    this._ctx = this.canvas.getContext("2d");
  }

  _renderThree(t) {
    const { renderer, scene, camera, group, core, coreMat, shell, shellMat, aura, auraMat, ring1, ringMat1, ring2, ringMat2, particles, pMat } = this._three;
    const pal = PALETTES[this.theme];
    const st = this.state;
    const waiting = st === "WAITING_APPROVAL" || st === "EXECUTING";

    const cMain = waiting ? pal.amber : pal.core;
    const cSub = waiting ? pal.core : pal.accent;
    coreMat.color.setHex(cMain);
    auraMat.color.setHex(cMain);
    ringMat1.color.setHex(cMain);
    ringMat2.color.setHex(cSub);
    shellMat.color.setHex(cSub);
    pMat.color.setHex(cMain);

    const coreScale =
      st === "SPEAKING" ? 1 + Math.sin(t * 9.5) * 0.09 + Math.sin(t * 4.2) * 0.04 :
      st === "LISTENING" ? 0.96 - Math.sin(t * 3.4) * 0.06 :
      st === "THINKING" ? 1 + Math.sin(t * 5.0) * 0.04 :
      waiting ? 1 + Math.sin(t * 2.2) * 0.025 :
      1 + Math.sin(t * 1.4) * 0.03;

    core.scale.setScalar(coreScale);
    aura.scale.setScalar(st === "LISTENING" ? 1.06 + Math.sin(t * 3.6) * 0.08 : 1 + (coreScale - 1) * 1.15);
    coreMat.opacity = waiting ? 0.76 : st === "SPEAKING" ? 0.85 : 0.72;
    ringMat1.opacity = st === "LISTENING" ? 0.85 : waiting ? 0.75 : 0.56;
    ringMat2.opacity = st === "THINKING" ? 0.7 : 0.4;

    const orbit = st === "THINKING" ? 1.55 : st === "SPEAKING" ? 0.75 : st === "LISTENING" ? 0.55 : 0.25;
    group.position.y = Math.sin(t * 1.2) * 0.05;
    shell.rotation.y = t * (orbit * 0.65);
    shell.rotation.x = t * (orbit * 0.25);
    ring1.rotation.z = t * orbit;
    ring2.rotation.y = -t * (orbit * 0.85);
    particles.rotation.y = t * (orbit * 0.42);
    renderer.render(scene, camera);
  }

  _render2D(t) {
    const ctx = this._ctx;
    const dpr = this._dpr || 1;
    const w = this.canvas.width / dpr;
    const h = this.canvas.height / dpr;
    const pal = PALETTES[this.theme];
    const st = this.state;
    const waiting = st === "WAITING_APPROVAL" || st === "EXECUTING";
    const main = waiting ? pal.cssAmber : pal.cssCore;
    const sub = waiting ? pal.cssCore : pal.cssAccent;

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const cx = w / 2;
    const cy = h / 2 + Math.sin(t * 1.2) * 4;
    const baseR = Math.min(w, h) * 0.22;
    const pulse =
      st === "SPEAKING" ? 1 + Math.sin(t * 9.5) * 0.09 :
      st === "LISTENING" ? 0.96 - Math.sin(t * 3.4) * 0.06 :
      st === "THINKING" ? 1 + Math.sin(t * 4.8) * 0.04 :
      1 + Math.sin(t * 1.4) * 0.03;

    // Ambient halo
    const aura = ctx.createRadialGradient(cx, cy, baseR * 0.3, cx, cy, baseR * 2.1);
    aura.addColorStop(0, waiting ? "rgba(245,158,11,0.34)" : this.theme === "warm" ? "rgba(245,158,11,0.28)" : "rgba(34,211,238,0.28)");
    aura.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = aura;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR * 2.1, 0, Math.PI * 2);
    ctx.fill();

    // Orbiting rings
    const speed = st === "THINKING" ? 1.8 : st === "SPEAKING" ? 0.9 : 0.35;
    ctx.strokeStyle = main;
    ctx.globalAlpha = st === "LISTENING" ? 0.85 : 0.55;
    ctx.lineWidth = 1.6;
    ctx.beginPath();
    ctx.ellipse(cx, cy, baseR * 1.55, baseR * 0.56, t * speed * 0.5, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = sub;
    ctx.globalAlpha = st === "THINKING" ? 0.72 : 0.42;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.ellipse(cx, cy, baseR * 1.72, baseR * 0.62, -t * speed * 0.4 + 0.8, 0, Math.PI * 2);
    ctx.stroke();

    // Listening inward ripple
    if (st === "LISTENING") {
      const rPhase = (t * 0.9) % 1;
      ctx.strokeStyle = main;
      ctx.globalAlpha = rPhase * 0.65;
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR * (1.9 - rPhase * 0.9), 0, Math.PI * 2);
      ctx.stroke();
    }

    // Core sphere
    ctx.globalAlpha = 1;
    const core = ctx.createRadialGradient(cx - baseR * 0.25, cy - baseR * 0.25, baseR * 0.1, cx, cy, baseR * pulse);
    core.addColorStop(0, "#ffffff");
    core.addColorStop(0.35, main);
    core.addColorStop(1, sub);
    ctx.fillStyle = core;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR * pulse, 0, Math.PI * 2);
    ctx.fill();

    // Orbiting particles
    ctx.fillStyle = main;
    for (let i = 0; i < 16; i++) {
      const a = t * speed + (i / 16) * Math.PI * 2;
      const px = cx + Math.cos(a) * baseR * 1.65;
      const py = cy + Math.sin(a) * baseR * 0.62;
      ctx.globalAlpha = 0.45 + Math.sin(a) * 0.35;
      ctx.beginPath();
      ctx.arc(px, py, 2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  _loop(now) {
    const dt = Math.min(0.05, (now - this._last) / 1000);
    this._last = now;
    this._t += dt;
    if (this._active) {
      if (this.mode === "3d" && this._three) this._renderThree(this._t);
      else if (this._ctx) this._render2D(this._t);
    }
    requestAnimationFrame((n) => this._loop(n));
  }
}

/**
 * Swappable presence module factory. Replace this file to plug in any custom
 * 2D/3D avatar without touching app.js.
 */
export function createPresence(container, canvas) {
  return new HolographicCore(canvas || container.querySelector("canvas"), container);
}
