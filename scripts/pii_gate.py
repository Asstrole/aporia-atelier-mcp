#!/usr/bin/env python3
"""Zero-PII gate for aporia-atelier-mcp."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "dist", "build", ".pytest_cache"}
SKIP_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".woff", ".woff2", ".zip", ".sqlite", ".pyc"}

PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("home path", re.compile("/" + "home/" + r"[a-z0-9_.-]+", re.I)),
    ("user path", re.compile("/" + "Users/" + r"[A-Za-z0-9_.-]+")),
    ("windows path", re.compile(r"[A-Z]:\\" + "Users" + r"\\")),
    (
        "non-noreply email",
        re.compile(
            r"[A-Za-z0-9._%+-]+@(?!users\.noreply\.github\.com|example\.(?:org|com)|b\.example)[A-Za-z0-9.-]+\.[a-z]{2,}",
            re.I,
        ),
    ),
    ("api key", re.compile(r"(?:sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|ghp_[A-Za-z0-9]{30,})")),
    ("retired flower vestige", re.compile("\U0001F338")),
    ("legacy archive path", re.compile("_Archive_" + "OneNote_", re.I)),
    ("legacy layer 2 name", re.compile("Taxonomy " + "PDF Triage", re.I)),
]


def _load_external_patterns() -> list[tuple[str, re.Pattern[str]]]:
    ext = os.environ.get("PII_PATTERNS_FILE", "").strip()
    if not ext:
        return []
    p = Path(ext)
    if not p.is_file():
        return []
    loaded: list[tuple[str, re.Pattern[str]]] = []
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        try:
            loaded.append(("external pattern", re.compile(line, re.I)))
        except re.error:
            pass
    return loaded


def main() -> int:
    pats = PATTERNS + _load_external_patterns()
    hits = 0
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.endswith(".egg-info")]
        for fn in filenames:
            fp = Path(dirpath) / fn
            if fp.suffix.lower() in SKIP_EXTS:
                continue
            try:
                text = fp.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = fp.relative_to(ROOT)
            for li, line in enumerate(text.splitlines(), 1):
                for label, rx in pats:
                    if rx.search(line):
                        hits += 1
                        print(f"{rel}:{li}: {label}")
    print(f"[pii-gate] {hits} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
