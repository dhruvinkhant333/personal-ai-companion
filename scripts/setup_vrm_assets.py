"""One-time offline-first asset fetcher for the MToon cel-shaded 3D VRM stage.

Pure Python stdlib (urllib.request). NOT called during tests or server runtime.
Usage:
    python3 scripts/setup_vrm_assets.py          # Download missing vendor JS + starter VRM
    python3 scripts/setup_vrm_assets.py --check  # Verify installed files & byte sizes (offline)
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VENDOR_DIR = REPO_ROOT / "src" / "assistant" / "ui" / "static" / "vendor"
ARIA_VRM = REPO_ROOT / "data" / "entities" / "aria" / "avatar.vrm"

THREE_VER = "0.170.0"
THREE_VRM_VER = "3.3.3"

ASSETS: list[tuple[str, Path, str]] = [
    (
        "three.module.min.js",
        VENDOR_DIR / "three.module.min.js",
        f"https://cdn.jsdelivr.net/npm/three@{THREE_VER}/build/three.module.min.js",
    ),
    (
        "GLTFLoader.js",
        VENDOR_DIR / "GLTFLoader.js",
        f"https://cdn.jsdelivr.net/npm/three@{THREE_VER}/examples/jsm/loaders/GLTFLoader.js",
    ),
    (
        "BufferGeometryUtils.js",
        VENDOR_DIR / "BufferGeometryUtils.js",
        f"https://cdn.jsdelivr.net/npm/three@{THREE_VER}/examples/jsm/utils/BufferGeometryUtils.js",
    ),
    (
        "three-vrm.module.min.js",
        VENDOR_DIR / "three-vrm.module.min.js",
        f"https://cdn.jsdelivr.net/npm/@pixiv/three-vrm@{THREE_VRM_VER}/lib/three-vrm.module.min.js",
    ),
    (
        "three-vrm-animation.module.min.js",
        VENDOR_DIR / "three-vrm-animation.module.min.js",
        f"https://cdn.jsdelivr.net/npm/@pixiv/three-vrm-animation@{THREE_VRM_VER}/lib/three-vrm-animation.module.min.js",
    ),
    (
        "AvatarSample_B.vrm",
        ARIA_VRM,
        "https://raw.githubusercontent.com/josephrocca/ChatVRM-js/main/avatars/AvatarSample_B.vrm",
    ),
]


def _three_matches_version(path: Path, expected_ver: str) -> bool:
    if not path.is_file() or path.stat().st_size <= 0:
        return False
    minor = expected_ver.split(".")[1]
    try:
        head = path.read_text(encoding="utf-8", errors="ignore")[:1024]
    except OSError:
        return False
    return bool(re.search(rf'(?:REVISION|const\s+t)\s*=\s*["\']{re.escape(minor)}["\']', head))


def _check_assets() -> int:
    ok = True
    for label, path, _url in ASSETS:
        if path.is_file() and path.stat().st_size > 0:
            if label == "three.module.min.js" and not _three_matches_version(path, THREE_VER):
                print(f"[MISMATCH] {label:27s} {path.stat().st_size:>10,d} bytes  (expected r{THREE_VER.split('.')[1]})")
                ok = False
            else:
                print(f"[OK]      {label:28s} {path.stat().st_size:>10,d} bytes  ({path.relative_to(REPO_ROOT)})")
        else:
            print(f"[MISSING] {label:28s} {'0':>10s} bytes  ({path.relative_to(REPO_ROOT)})")
            ok = False
    return 0 if ok else 1


def _download(url: str, dest: Path, patch_gltf: bool = False) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "personal-ai-companion-setup/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read()
    if not data:
        raise RuntimeError(f"Empty response from {url}")
    if patch_gltf:
        text = data.decode("utf-8")
        text = text.replace("../utils/BufferGeometryUtils.js", "./BufferGeometryUtils.js")
        text = text.replace("three/examples/jsm/utils/BufferGeometryUtils.js", "./BufferGeometryUtils.js")
        data = text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".vrm_dl_", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return len(data)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch offline Three.js/VRM vendor files and starter CC0 VRM.")
    parser.add_argument("--check", action="store_true", help="Verify downloaded assets offline without network calls.")
    parser.add_argument("--force", action="store_true", help="Re-download files even if they already exist.")
    args = parser.parse_args()

    if args.check:
        return _check_assets()

    failed = False
    for label, path, url in ASSETS:
        version_mismatch = label == "three.module.min.js" and path.is_file() and not _three_matches_version(path, THREE_VER)
        if not args.force and not version_mismatch and path.is_file() and path.stat().st_size > 0:
            print(f"[SKIP]    {label:28s} {path.stat().st_size:>10,d} bytes  (already exists)")
            continue
        if version_mismatch:
            print(f"[UPDATE]  {label} version mismatch; replacing with {THREE_VER}", flush=True)
        print(f"[FETCH]   {label} <- {url}", flush=True)
        try:
            nbytes = _download(url, path, patch_gltf=(label == "GLTFLoader.js"))
            print(f"[SAVED]   {label:28s} {nbytes:>10,d} bytes  ({path.relative_to(REPO_ROOT)})")
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
            print(f"[ERROR]   {label}: {exc}", file=sys.stderr)
            failed = True
    return 1 if failed else _check_assets()


if __name__ == "__main__":
    raise SystemExit(main())
