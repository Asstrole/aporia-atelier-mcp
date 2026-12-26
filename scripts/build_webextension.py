#!/usr/bin/env python3
"""Package browser-extension/ into dist/aporia-notebooklm-bridge.zip (deterministic, zero dependencies)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "browser-extension"
DIST_DIR = ROOT / "dist"


def build_zip(out_dir: Path = DIST_DIR) -> Path:
    manifest = json.loads((EXT_DIR / "manifest.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    out_dir.mkdir(parents=True, exist_ok=True)
    out_zip = out_dir / f"aporia-notebooklm-bridge-v{version}.zip"
    files = sorted(p for p in EXT_DIR.rglob("*") if p.is_file())
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fp in files:
            rel = fp.relative_to(EXT_DIR).as_posix()
            info = zipfile.ZipInfo(rel, date_time=(2026, 12, 26, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, fp.read_bytes())
    return out_zip


if __name__ == "__main__":
    built = build_zip()
    print(f"[webextension] built {built.relative_to(ROOT)} ({built.stat().st_size} bytes)")
