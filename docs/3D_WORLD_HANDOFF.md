# 3D World Handoff — Milestone 11B-3 Sandbox

Self-contained technical handoff for resuming or upgrading the local-first 3D anime world.

## 1. Status & Git Checkpoint

- **State:** Frozen / paused at **Milestone 11B-3** (`127/127` offline unit tests passing under both `python3` and `.venv/bin/python`).
- **Target checkpoint refs:** tag `v0.11b-3d-sandbox` / branch `archive/3d-world-sandbox` (create locally before large Interaction-First edits if not yet tagged).
- **Current active focus:** Interaction-First Aria — natural banter, expressive voice/face, and real desktop/screen awareness over the decoupled `127.0.0.1:8765` HTTP/SSE bridge.
- **Related decisions:** `docs/DECISIONS.md` rows 25–30.
- **Test suites:** `tests/test_milestone11a.py`, `tests/test_milestone11b1.py`, `tests/test_milestone11b2.py`, `tests/test_milestone11b3.py`.

## 2. Exact 3D Module Map

| File / Route | Lines | Responsibility |
|---|---:|---|
| `src/assistant/ui/static/world_3d.js` | 312 | Mode B builders: `buildStarterAnimeRoom()` (cel-shaded bedroom, sky/clouds, swaying curtains) and `loadGlbToonWorld()` (true-scale `.glb` toonizer, `MeshToonMaterial` + 3-step gradient, `EdgesGeometry` ink outlines capped at `25k` tris, `1024px` texture downscale, `disposeWorld()`), plus `collectColliders`, `findSafeSpawnPoint`, `sampleGroundY`, `probeObstacle`, `detectWalkableFloorY`, `fogColorForSlot`. |
| `src/assistant/ui/static/vrm_stage.js` | 761 | Three.js renderer (`pixelRatio <= 1.5`, 30/60 FPS, `document.hidden` pause), MToon cel styling, VRM 0.x/1.0 expression blending + blink + 20–30 Hz lip-sync, SpringBone wind sync, Mode A (2D wallpaper) ↔ Mode B (3D room/world) switch, `walk` controller (`if (this._walking)` raycast gating), click-to-walk (`moved < 6px`) vs drag-orbit (`moved >= 6px`), collision-aware Spring-Arm follow camera, `THREE.FogExp2`, live `Vector3.project()` pin projection, Edit Scene orbit/pan/zoom + `pickWorldPoint()`. |
| `src/assistant/ui/static/vrm_motion.js` | 205 | Layered skeletal motion engine with downward arm clamps (`lArmZ ∈ [-1.28, -1.12]`, `rArmZ ∈ [1.12, 1.28]`, Y-only elbow flex), Mode B seated hip/knee poses (`at_desk`/`seated_relaxed`), walk cycle, and drop-in `.vrma` mocap via `AnimationMixer` + `VRMAnimationLoaderPlugin` + `createVRMAnimationClip` with `0.35s` crossfades and graceful procedural fallback. |
| `src/assistant/ui/static/presence.js` | 599 | Full-viewport stage coordinator bridging `app.js`/`settings.js` to `VRMStage`; hides `bg.jpg`/`fg.png` in Mode B, manages projected 3D `.anchor-dot` pins (aliased `study_desk↔desk`, `lounge_spot↔bed`), toggles `pin-mode`/`edit-mode`, exposes `setFloorOffset`/`getView3dState`/`resetView3d`/`setPinActive`. |
| `scripts/setup_vrm_assets.py` | 142 | Offline-first stdlib fetcher/verifier (`--check`) for pinned `three@0.170.0`, `GLTFLoader.js`, `BufferGeometryUtils.js`, `@pixiv/three-vrm@3.3.3`, `@pixiv/three-vrm-animation@3.3.3`, and starter `data/entities/aria/avatar.vrm`. |

### Backend Routes (`src/assistant/ui/server.py` + `life/engine.py` + `entities/registry.py`)

- `GET /api/entities/<id>/avatar` — traversal-safe `.vrm` (or image) avatar binary.
- `GET /api/entities/<id>/animations` — JSON list of `.vrma` filenames in `data/entities/<id>/animations/` (empty list if missing).
- `GET /api/entities/<id>/animations/<file>` — traversal-safe `.vrma` binary (`400`/`404` on invalid/non-`.vrma`).
- `GET /api/scenes/<place>/model` — traversal-safe `data/scenes/<place>/scene.glb` binary (`400`/`404` on invalid/missing).
- `GET /api/worlds` (alias of `/api/world`) — place discovery with `has_glb`, `glb_url`, `render_mode` (`"2d" | "3d_starter" | "3d_glb"`), `anchors_3d`, and `view_3d`.
- `POST /api/worlds/mode` — CSRF-checked toggle (`"3d_starter" ↔ "2d"`, persisted in `scene.json`; `.glb` folders locked to `"3d_glb"`).
- `POST /api/worlds/view3d` — CSRF-checked persistence/reset for `view_3d` (`cam_pos`, `cam_target`, `floor_offset`, `model_scale`).
- `POST /api/world/anchors` — accepts optional 3D `pos: [x,y,z]` + `yaw` saved into `anchors_3d`.

### Test Fixtures / Local Drop-Ins

- `data/entities/aria/avatar.vrm`, `expressions.json`, optional `animations/{idle,walk,sit,talk,think,wave}.vrma`.
- `data/scenes/<place>/scene.glb` auto-activates `"3d_glb"`; `data/scenes/rooftop/bg.jpg` stays Mode A `"2d"`.
- `data/scenes/home/` defaults to `"3d_starter"` unless `scene.json` locks `"render_mode": "2d"`.

## 3. What Works & Known Limits

**Working well**
- MToon cel-shaded VRM 0.x and 1.0 avatars with expressions, double-blink, head look-at, lip-sync, and SpringBone hair sway.
- Optional `.vrma` mocap loading with `0.35s` crossfades and zero-error procedural fallback when clips are absent.
- Built-in `3d_starter` anime bedroom with drifting `timeSlot` clouds, warm lamp glow, and breeze-synced swaying curtains.
- True-scale `.glb` worlds (`2.5–80m` kept 1:1; only `>120m` or `<1.8m` normalized) with `1024px` texture downscaling, ink outlines (`<=25k` tris), and `THREE.FogExp2`.
- Spiral open-space spawn finder (`normal.y > 0.65`, `1.8m` headroom), moving-only `sampleGroundY` (step-up `<=0.65m`, drop `<=2.5m`) + `probeObstacle` (`0.45m`), click-to-walk, and obstruction-pulled Spring-Arm follow camera.
- Deterministic anchor aliases (`chair`/`kursi`/`cher`/`desk` → `study_desk`/`desk`, `lounge`/`so jao` → `bed`/`lounge_spot`) with distinct EN/Hinglish acks.

**Known limits**
- **360° photosphere / sky-dome `.glb`s** contain inverted shells or giant backdrop spheres with no walkable flat floor mesh, so they cannot support grounded walking or obstacle probes.
- **Random untagged Sketchfab `.glb`s** lack semantic metadata (no tagged chairs/beds/desks/collision proxies), so Aria can only walk/raycast raw triangles — she cannot reliably know *which* object is a chair to sit on or *where* doors/stairs lead.
- `EdgesGeometry` outlines only run on meshes `<= 25k` tris to avoid FPS collapse on dense downloaded assets.
- `vrm_stage.js` is `761` lines; split out orbit/camera controller if resuming heavy 3D work.
- Live WebGL visual checks on `garden`/`inn`/`lab` `.glb` assets still require manual run via `scripts/run_ui.py`.

## 4. Hardware Guardrails (RTX 3050 6 GB VRAM)

- **LLM budget:** `qwen3.5:4b` stays **100% GPU** (~3.7–4.3 GB VRAM).
- **3D stage hard budget:** **<= 350–400 MB VRAM** (never starve Ollama into CPU offload).
- **Mandatory rules:**
  - `renderer.setPixelRatio(Math.min(devicePixelRatio || 1, 1.5))`
  - Auto-downscale all loaded `.glb` textures to `<= 1024px` (`MAX_TEX_DIM = 1024`).
  - Zero real-time shadow maps (`castShadow = receiveShadow = false`); use baked lightmaps/AO instead.
  - Always invoke `disposeWorld()` (geometries + materials + non-shared textures) on every world switch and `destroy()`.
  - Keep raycasts (`sampleGroundY` / `probeObstacle`) strictly gated behind `if (this._walking)` (~0% idle CPU).
  - Pause `requestAnimationFrame` on `document.hidden`; cap idle mode at `30 FPS` (`60 FPS` only while moving/active).

## 5. Future Demon Slayer / Ufotable-Style 3D Upgrade Blueprint

1. **Custom Blender rooms with baked lighting + semantic mesh prefixes**
   - Author compact, stylized anime rooms (`<150k` total tris, `<=1024px` atlases) with Cycles/Eevee **baked lighting & soft shadows** in base/emissive maps.
   - Name meshes semantically so `world_3d.js` auto-wires interactivity with zero manual pinning:
     - `Walk_*` — walkable floor / stair colliders
     - `Sit_*` — seat anchors (raycast seat top Y + forward facing normal → `at_desk` / `seated_relaxed`)
     - `Prop_*` — interactive objects (desk lamp toggle, window curtain view, tea mug, bookshelf)
     - `Wall_*` / `Col_*` — lightweight invisible collision boxes (faster & cleaner than raw visual mesh raycasts)
2. **Ufotable-inspired rendering polish (still light on 3050)**
   - Optional depth + normal **edge-detection anime ink outline pass** (crisp uniform line weight vs `EdgesGeometry`).
   - Subtle selective **bloom** on warm desk lamps, sunset window rim, and moonlight shafts (half-res target).
   - Lightweight **2D/instanced atmospheric particles**: floating dust motes, drifting sakura petals/snow outside windows, and angled additive god-ray planes synced to `timeSlot`.
3. **High-craft drop-in character + mocap**
   - Custom anime `.vrm` with clean MToon ramp textures, crisp facial blendshapes (VRM 1.0), and tuned SpringBones (hair/sleeve/ribbon).
   - Full set of clean looping `.vrma` clips (`idle`, `walk`, `sit`, `talk`, `think`, `wave`) dropped into `data/entities/aria/animations/` — zero code changes required.
4. **Decoupled engine option (Godot 4 Vulkan)**
   - Because the Python backend exposes pure loopback HTTP/SSE (`127.0.0.1:8765`: `/api/chat`, `/api/voice/*`, `/api/world*`, `/api/entities/*`), a future **Godot 4 Vulkan** desktop frontend can replace Three.js for superior anime shaders, SDFGI/baked global illumination, and smooth physics — keeping memory, learning, voice, and LLM routing completely untouched.

## 6. Resuming Checklist

1. `python3 scripts/setup_vrm_assets.py --check`
2. `python3 -m unittest tests/test_milestone11b2.py tests/test_milestone11b3.py -v`
3. Start UI: `.venv/bin/python scripts/run_ui.py` → `Settings -> Worlds` (toggle `3D Room` or load `.glb` folder).
4. Before adding 3D shaders or splitting `vrm_stage.js`, preserve all `test_milestone11b1/b2/b3` invariants (`<=320` lines for `world_3d.js`, `<=220` lines for `vrm_motion.js`, zero external URLs outside `vendor/`).
