"""Read-only Obsidian & Aporia Atelier Suite intelligence adapter (strict secret stripping)."""
from __future__ import annotations

import json
import os
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .config import AporiaConfig, is_blocked_vault_path, resolve_within_root

SUITE_PLUGINS: list[tuple[str, str, str]] = [
    ("taxonomy-notetaker", "Taxonomy Note-Taker", "1"),
    ("qualitative-studio", "Qualitative Studio", "1.5"),
    ("taxonomy-pdf-triage", "Taxonomy Triage", "2"),
    ("taxonomy-constellation", "Taxonomy Constellation", "3"),
    ("evidence-loom", "Evidence Loom", "3.5"),
    ("citation-provenance", "Citation Provenance Auditor", "4"),
    ("taxonomy-zotero-sync", "Zotero Desk", "0"),
    ("atelier-organon", "Atelier Organon", "5"),
    ("vault-fleet-sync", "Vault Fleet Sync", "infra"),
]

_SECRET_KEY_RE = re.compile(
    r"(?:api[_-]?key|token|secret|password|credential|bearer|oauth|private[_-]?key|github[_-]?pat|authorization)",
    re.I,
)
_SECRET_VALUE_RE = re.compile(
    r"(?:"
    r"(?i:Bearer)\s+[A-Za-z0-9._~+/-]{16,}=*"
    r"|sk-ant-[A-Za-z0-9_-]{12,}"
    r"|sk-proj-[A-Za-z0-9_-]{12,}"
    r"|sk-[A-Za-z0-9_-]{12,}"
    r"|AIza[0-9A-Za-z_-]{16,}"
    r"|gsk_[A-Za-z0-9]{12,}"
    r"|github_pat_[A-Za-z0-9_]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{16,}"
    r"|xai-[A-Za-z0-9_-]{12,}"
    r"|pplx-[A-Za-z0-9_-]{12,}"
    r"|hf_[A-Za-z0-9]{16,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}=*"
    r")"
)
_OBSIDIAN_URI_RE = re.compile(r"""obsidian://[^\s"'`<>|)]+""", re.IGNORECASE)
_PRIVATE_PATH_RE = re.compile(
    r"""(?:file://(?:/var)?/(?:home|Users)/[^/\s"'`<>]+(?:/[^\s"'`<>|),;{}]*)?|(?<![A-Za-z0-9.-])(?:/var)?/(?:home|Users)/[^/\s"'`<>]+(?:/[^\s"'`<>|),;{}]*)?|[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s"'`<>]+(?:[\\/]+[^\s"'`<>|),;{}]*)?)"""
)
_CHRONICLE_LEVEL_ORDER = ("L0", "L1", "L1.5", "L2", "L3", "L3.5", "L4", "L5")
_CHRONICLE_UPSTREAM: dict[str, tuple[str, ...]] = {
    "L0": (),
    "L1": ("L0",),
    "L1.5": ("L0", "L1"),
    "L2": ("L0", "L1"),
    "L3": ("L1", "L2"),
    "L3.5": ("L1", "L1.5", "L2", "L3"),
    "L4": ("L0", "L3.5"),
    "L5": ("L2", "L4"),
}
_CHRONICLE_STATE_RE = re.compile(r"<!--\s*AA_CHRONICLE_STATE_JSON\s+([\s\S]*?)\s*-->")
_CHRONICLE_LEVEL_RE = re.compile(r"<!--\s*AA_CHRONICLE_LEVEL_DATA:([A-Z0-9.]+)\s+([\s\S]*?)\s*-->")


def _normalize_chronicle_level_code(raw: str | None) -> str | None:
    if raw is None:
        return None
    v = str(raw).strip().lower()
    if not v:
        return None
    mapping = {
        "l0": "L0", "0": "L0",
        "l1": "L1", "1": "L1",
        "l1.5": "L1.5", "l15": "L1.5", "1.5": "L1.5",
        "l2": "L2", "2": "L2",
        "l3": "L3", "3": "L3",
        "l3.5": "L3.5", "l35": "L3.5", "3.5": "L3.5",
        "l4": "L4", "4": "L4",
        "l5": "L5", "l5-ai": "L5", "l5-fleet": "L5", "5": "L5",
    }
    return mapping.get(v)


def _compute_chronicle_traffic_lights_py(levels: dict[str, Any]) -> dict[str, Any]:
    by_level: dict[str, Any] = {}
    upstream_roots: dict[str, set[str]] = {}
    green = 0
    orange = 0
    off = 0
    for code in _CHRONICLE_LEVEL_ORDER:
        lv = levels.get(code) if isinstance(levels, dict) else None
        if not isinstance(lv, dict) or not lv.get("hasRun"):
            off += 1
            by_level[code] = {"code": code, "light": "off", "reasons": []}
            continue
        reasons: list[str] = []
        changed_roots: set[str] = set()
        snap = lv.get("upstreamSnapshot") if isinstance(lv.get("upstreamSnapshot"), dict) else {}
        for up in _CHRONICLE_UPSTREAM.get(code, ()):
            up_lv = levels.get(up) if isinstance(levels, dict) else None
            if not isinstance(up_lv, dict) or not up_lv.get("hasRun"):
                continue
            direct = False
            snap_fp = str(snap.get(up) or "")
            up_fp = str(up_lv.get("outputFingerprint") or "")
            if snap_fp and up_fp and snap_fp != up_fp:
                reasons.append(f"Upstream {up} output changed since this {code} run")
                changed_roots.add(up)
                direct = True
            up_roots = upstream_roots.get(up)
            if not direct and up_roots:
                via = ", ".join(sorted(up_roots))
                reasons.append(f"Upstream {up} is stale (changed via {via})")
                changed_roots.update(up_roots)
        if changed_roots:
            upstream_roots[code] = changed_roots
        stale_reason = str(lv.get("staleReason") or "").strip()
        if stale_reason:
            reasons.append(stale_reason)
        is_orange = len(reasons) > 0
        if is_orange:
            orange += 1
        else:
            green += 1
        by_level[code] = {"code": code, "light": "orange" if is_orange else "green", "reasons": reasons}
    overall = "orange" if orange > 0 else "green" if green > 0 else "off"
    return {
        "overallStatus": overall,
        "greenCount": green,
        "orangeCount": orange,
        "offCount": off,
        "completedCount": green + orange,
        "totalStages": len(_CHRONICLE_LEVEL_ORDER),
        "byLevel": by_level,
    }
_SKIP_WALK_DIRS = {".git", ".trash", "_QDA_Exports", "_QDA_Imports", "node_modules"}
_HEX_OR_NUM_RE = re.compile(r"^(?:[0-9]+|[0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$", re.I)
_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _strip_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_secrets(v)
            for k, v in obj.items()
            if not _SECRET_KEY_RE.search(str(k))
        }
    if isinstance(obj, list):
        return [_strip_secrets(item) for item in obj]
    return obj


def _is_unspaced_script_char(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x30FF      # Hiragana & Katakana
        or 0x31F0 <= cp <= 0x31FF   # Katakana Phonetic Extensions
        or 0x3400 <= cp <= 0x4DBF   # CJK Unified Ideographs Extension A
        or 0x4E00 <= cp <= 0x9FFF   # CJK Unified Ideographs
        or 0xF900 <= cp <= 0xFAFF   # CJK Compatibility Ideographs
        or 0x20000 <= cp <= 0x2FA1F # CJK Unified Ideographs Extensions B-F / Compat
        or 0x0E00 <= cp <= 0x0E7F   # Thai
        or 0x0E80 <= cp <= 0x0EFF   # Lao
        or 0x1780 <= cp <= 0x17FF   # Khmer
        or 0x1000 <= cp <= 0x109F   # Myanmar
    )


def _is_irb_word_char(ch: str) -> bool:
    """True for spaced-script alphanumeric word chars (excludes '_' and CJK/Thai/Lao/Khmer)."""
    return bool(ch) and ch.isalnum() and not _is_unspaced_script_char(ch)


_IRB_TRAILING_WORD_GUARD = r"(?![^\W_\u0E00-\u0EFF\u1000-\u109F\u1780-\u17FF\u3040-\u30FF\u31F0-\u31FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF])"


def _compile_irb_real_pattern(real_nfc: str) -> str:
    tokens = [tok for tok in re.split(r"[\s_]+", real_nfc) if tok]
    if not tokens:
        pat = re.escape(real_nfc)
    else:
        escaped = [
            re.escape(tok.replace("\u2019", "'")).replace("'", r"['\u2019]")
            for tok in tokens
        ]
        pat = r"[\s_]+".join(escaped)
    if real_nfc and _is_irb_word_char(real_nfc[-1]):
        pat += _IRB_TRAILING_WORD_GUARD
    return pat


class VaultIRBScrubber:
    """Shared fail-closed vault IRB pseudonym scrubber with Unicode NFC & boundary checks."""

    def __init__(self, vault_path: Path | None) -> None:
        self._vault_path = vault_path
        self._cache: tuple[str, int, int, re.Pattern[str] | None, dict[str, str]] | None = None

    def _vault_root(self) -> Path | None:
        p = self._vault_path
        return p.resolve() if p and p.is_dir() else None

    def _get_matcher(self) -> tuple[re.Pattern[str] | None, dict[str, str]]:
        root = self._vault_root()
        if not root:
            return None, {}
        key_file = root / "_IRB_Key_Local_Only" / "pseudonyms.json"
        if not key_file.exists() and not key_file.is_symlink():
            self._cache = None
            return None, {}
        try:
            st = key_file.stat()
            mtime_ns, size = st.st_mtime_ns, st.st_size
        except OSError as exc:
            raise ValueError(
                "IRB Shield key file '_IRB_Key_Local_Only/pseudonyms.json' exists but is unreadable; "
                "failing closed to prevent participant PII disclosure."
            ) from exc
        key_str = str(key_file)
        if self._cache and self._cache[0] == key_str and self._cache[1] == mtime_ns and self._cache[2] == size:
            return self._cache[3], self._cache[4]
        try:
            data = json.loads(key_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                "IRB Shield key file '_IRB_Key_Local_Only/pseudonyms.json' exists but is unreadable or corrupt; "
                "failing closed to prevent participant PII disclosure."
            ) from exc
        if not isinstance(data, dict):
            raise ValueError(
                "IRB Shield key file '_IRB_Key_Local_Only/pseudonyms.json' has invalid schema (expected JSON object); "
                "failing closed to prevent participant PII disclosure."
            )
        if data.get("enabled") is False:
            self._cache = (key_str, mtime_ns, size, None, {})
            return None, {}
        entries = None
        for key in ("entries", "participants", "pseudonyms", "mappings"):
            if key in data:
                entries = data.get(key)
                break
        if entries is None:
            entries = []
        if not isinstance(entries, (list, dict)):
            raise ValueError(
                "IRB Shield key file '_IRB_Key_Local_Only/pseudonyms.json' has invalid entries format; "
                "failing closed to prevent participant PII disclosure."
            )
        pairs: list[tuple[str, str]] = []
        if isinstance(entries, list):
            for row in entries:
                if not isinstance(row, dict):
                    continue
                pseudo = str(row.get("pseudonym") or row.get("token") or row.get("code") or "").strip()
                if not pseudo:
                    continue
                raw_variants: list[Any] = [row.get("real"), row.get("original"), row.get("realName")]
                aliases = row.get("aliases")
                if isinstance(aliases, list):
                    raw_variants.extend(aliases)
                for rv in raw_variants:
                    real = unicodedata.normalize("NFC", str(rv or "")).strip()
                    if real and len(real) >= 2:
                        pairs.append((real, pseudo))
        else:
            for real, pseudo in entries.items():
                r_s = unicodedata.normalize("NFC", str(real)).strip()
                p_s = str(pseudo).strip()
                if r_s and p_s and len(r_s) >= 2:
                    pairs.append((r_s, p_s))
        pairs.sort(key=lambda kv: len(kv[0]), reverse=True)
        lookup: dict[str, str] = {}
        parts: list[str] = []
        _BAD_KEYS = {"__proto__", "constructor", "prototype"}
        for real_nfc, pseudo in pairs:
            raw_low = real_nfc.strip().casefold()
            lk = re.sub(r"[\s_]+", " ", real_nfc.replace("\u2019", "'")).strip().casefold()
            if not lk or raw_low in _BAD_KEYS or lk in _BAD_KEYS:
                continue
            if lk not in lookup:
                lookup[lk] = pseudo
                parts.append(_compile_irb_real_pattern(real_nfc))
        rx = re.compile("|".join(parts), re.IGNORECASE) if parts else None
        self._cache = (key_str, mtime_ns, size, rx, lookup)
        return rx, lookup

    def ensure_valid(self) -> None:
        """Fail closed immediately if _IRB_Key_Local_Only/pseudonyms.json exists but is corrupt/unreadable."""
        self._get_matcher()

    @property
    def is_active(self) -> bool:
        rx, lookup = self._get_matcher()
        return rx is not None and bool(lookup)

    def scrub_text(self, text: str) -> tuple[str, int]:
        if not text:
            self.ensure_valid()
            return text, 0
        rx, lookup = self._get_matcher()
        if rx is None or not lookup:
            return text, 0
        text_nfc = unicodedata.normalize("NFC", text)
        out_chunks: list[str] = []
        pos = 0
        count = 0
        n_len = len(text_nfc)
        while pos < n_len:
            m = rx.search(text_nfc, pos)
            if m is None:
                out_chunks.append(text_nfc[pos:])
                break
            start, end = m.span()
            matched = m.group(0)
            if not matched:
                out_chunks.append(text_nfc[pos:start + 1])
                pos = start + 1
                continue
            lead_blocked = _is_irb_word_char(matched[0]) and start > 0 and _is_irb_word_char(text_nfc[start - 1])
            trail_blocked = _is_irb_word_char(matched[-1]) and end < n_len and _is_irb_word_char(text_nfc[end])
            if lead_blocked or trail_blocked:
                out_chunks.append(text_nfc[pos:start + 1])
                pos = start + 1
                continue
            norm_key = re.sub(r"[\s_]+", " ", matched.replace("\u2019", "'")).strip().casefold()
            rep = lookup.get(norm_key) or lookup.get(matched.lower())
            if rep is None:
                out_chunks.append(text_nfc[pos:end])
                pos = end
                continue
            out_chunks.append(text_nfc[pos:start])
            out_chunks.append(rep)
            count += 1
            pos = end
        return ("".join(out_chunks), count) if count > 0 else (text, 0)

    def scrub_value(self, obj: Any) -> tuple[Any, int]:
        """Recursively fail-closed IRB scrub any JSON-serializable value (dicts, lists, strings)."""
        self.ensure_valid()
        if isinstance(obj, str):
            return self.scrub_text(obj)
        if isinstance(obj, dict):
            out: dict[Any, Any] = {}
            total = 0
            for k, v in obj.items():
                k_clean, kn = self.scrub_text(k) if isinstance(k, str) else (k, 0)
                v_clean, vn = self.scrub_value(v)
                total += kn + vn
                out[k_clean] = v_clean
            return out, total
        if isinstance(obj, list):
            items: list[Any] = []
            total = 0
            for item in obj:
                sc, n = self.scrub_value(item)
                items.append(sc)
                total += n
            return items, total
        if isinstance(obj, tuple):
            items_t: list[Any] = []
            total = 0
            for item in obj:
                sc, n = self.scrub_value(item)
                items_t.append(sc)
                total += n
            return tuple(items_t), total
        return obj, 0


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None


def _frontmatter_end(text: str) -> tuple[str, int]:
    bom_off = 1 if text.startswith("\ufeff") else 0
    if not text.startswith("---", bom_off):
        return "", 0
    nl = text.find("\n", bom_off)
    if nl < 0 or text[bom_off:nl].rstrip("\r") != "---":
        return "", 0
    pos = nl + 1
    while pos < len(text):
        end = text.find("\n", pos)
        if end < 0:
            end = len(text)
        line = text[pos:end].rstrip("\r")
        if line in ("---", "..."):
            return text[nl + 1:pos], (end + 1 if end < len(text) else end)
        pos = end + 1
    return "", 0


_FENCE_START_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_FENCE_END_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})\s*$")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_SUBCODE_ATTR_RE = re.compile(r'data-(?:tnt-)?subcode\s*=\s*["\']([^"\']+)["\']', re.I)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_INLINE_TAG_RE = re.compile(r"(?:^|[\s,;(])#(\w[\w\-/:]*)")
_MARK_OR_U_RE = re.compile(r"<(mark|u)\b([^>]*)>([\s\S]*?)</\1>", re.I)
_SLOT_DATA_RE = re.compile(r'data-(?:taxonomy\s*=\s*["\']?slot-|tnt-slot\s*=\s*["\']?|slot\s*=\s*["\']?)([1-9])["\']?', re.I)
_SLOT_CLS_RE = re.compile(r"(?:hl|ul)-slot-([1-9])", re.I)
_TNT_CALLOUT_RE = re.compile(r"^\s*>\s*\[!tnt-([1-9])\][+-]?\s*(.*)$", re.I)
_TZS_DOT_RE = re.compile(r'class=["\']tzs-dot["\'][^>]*color:\s*(#[0-9a-f]{6})', re.I)
_EQ_HL_RE = re.compile(r"==([^\n=]+)==")
_MEMO_FM_RE = re.compile(r"^\s*qs_type\s*:\s*analytical-memo\s*$", re.M | re.I)
_MEMO_TITLE_RE = re.compile(r'^\s*title\s*:\s*["\']?([^"\'\r\n]+)', re.M)
_MEMO_CODES_RE = re.compile(r"^\s*(?:qs_codes|linked_codes)\s*:\s*\[([^\]]*)\]", re.M)
_MEMO_CALLOUT_RE = re.compile(r"^\s*>\s*\[!memo\][+-]?\s*(.*)$", re.I)
_BLOCKQUOTE_LINE_RE = re.compile(r"^\s*>")
_BLOCKQUOTE_STRIP_RE = re.compile(r"^\s*>\s?")
_QS_LEDGER_RE = re.compile(r"<!--\s*QS_LEDGER_V1\s*(\{.*?\})\s*-->", re.DOTALL)


def _strip_fences_and_inline_code(body: str) -> str:
    out_lines: list[str] = []
    in_fence = False
    marker = ""
    for line in body.split("\n"):
        m = _FENCE_START_RE.match(line)
        if not in_fence and m:
            in_fence = True
            marker = m.group(1)[0]
            out_lines.append("")
            continue
        if in_fence:
            if m and m.group(1)[0] == marker and _FENCE_END_RE.match(line):
                in_fence = False
                marker = ""
            out_lines.append("")
            continue
        # Mask inline backtick spans with spaces to keep line numbers stable
        out_lines.append(_INLINE_CODE_RE.sub(lambda mx: " " * len(mx.group(0)), line) if "`" in line else line)
    return "\n".join(out_lines)


def _extract_codes_from_tail(tail: str) -> list[str]:
    codes: list[str] = []
    seen: set[str] = set()
    if "subcode" in tail.lower():
        for cm in _SUBCODE_ATTR_RE.finditer(tail):
            c = cm.group(1).strip().lstrip("#").replace("::", "/")
            if c and c.lower() not in seen:
                seen.add(c.lower())
                codes.append(c)
    plain = _HTML_TAG_RE.sub(" ", tail) if "<" in tail else tail
    if "#" in plain:
        for tm in _INLINE_TAG_RE.finditer(plain):
            raw = tm.group(1).strip().replace("::", "/")
            if not raw or _HEX_OR_NUM_RE.match(raw):
                continue
            if raw.lower() not in seen:
                seen.add(raw.lower())
                codes.append(raw)
    return codes


class SuiteIntelligence:
    """Read-only inspector for Obsidian scholarly research vaults."""

    def __init__(self, config: AporiaConfig) -> None:
        self.config = config
        self._irb = VaultIRBScrubber(config.obsidian_vault_path)
        self._seg_file_cache: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}
        self._memo_file_cache: dict[str, tuple[int, int, list[dict[str, Any]]]] = {}

    def _scrub_string(self, text: str) -> tuple[str, int]:
        if not text:
            self._irb.ensure_valid()
            return text, 0
        cleaned = _SECRET_VALUE_RE.sub("[REDACTED_SECRET]", text)
        cleaned = _OBSIDIAN_URI_RE.sub("[REDACTED_OBSIDIAN_URI]", cleaned)
        cleaned = _PRIVATE_PATH_RE.sub("[REDACTED_PATH]", cleaned)
        return self._irb.scrub_text(cleaned)

    def _scrub_output_with_stats(self, obj: Any) -> tuple[Any, int]:
        self._irb.ensure_valid()
        if isinstance(obj, str):
            return self._scrub_string(obj)
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            total_hits = 0
            for k, v in obj.items():
                k_raw = str(k)
                if _SECRET_KEY_RE.search(k_raw):
                    continue
                k_clean, kn = self._scrub_string(k_raw)
                v_clean, vn = self._scrub_output_with_stats(v)
                total_hits += kn + vn
                if (
                    k_clean in out
                    and isinstance(out[k_clean], int)
                    and not isinstance(out[k_clean], bool)
                    and isinstance(v_clean, int)
                    and not isinstance(v_clean, bool)
                ):
                    out[k_clean] = out[k_clean] + v_clean
                else:
                    out[k_clean] = v_clean
            return out, total_hits
        if isinstance(obj, list):
            items: list[Any] = []
            total_hits = 0
            for item in obj:
                sc, n = self._scrub_output_with_stats(item)
                items.append(sc)
                total_hits += n
            return items, total_hits
        if isinstance(obj, tuple):
            items_t: list[Any] = []
            total_hits = 0
            for item in obj:
                sc, n = self._scrub_output_with_stats(item)
                items_t.append(sc)
                total_hits += n
            return items_t, total_hits
        return obj, 0

    def _scrub_output(self, obj: Any) -> Any:
        scrubbed, _ = self._scrub_output_with_stats(obj)
        return scrubbed

    def _vault_root(self) -> Path | None:
        p = self.config.obsidian_vault_path
        return p.resolve() if p and p.is_dir() else None

    def _query_zotero_suite_loopback(
        self,
        *,
        query: str | None = None,
        slot: str | None = None,
        limit: int = 100,
    ) -> dict[str, Any] | None:
        """Query Zotero Desktop's local /aporia-atelier/suite endpoint (127.0.0.1/localhost only)."""
        base = (self.config.zotero_base_url or "").rstrip("/")
        if not base:
            return None
        parsed_base = urllib.parse.urlparse(base)
        host = (parsed_base.hostname or "").lower()
        if host not in {"127.0.0.1", "localhost", "::1"}:
            return None
        params: dict[str, str] = {"limit": str(max(0, min(500, int(limit if limit is not None else 100))))}
        if limit == 0:
            params["include_segments"] = "0"
        if query:
            params["q"] = query
        if slot:
            params["slot"] = slot
        qs = urllib.parse.urlencode(params)
        url = f"{base}/aporia-atelier/suite?{qs}"
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Zotero-Allowed-Request": "1",
            },
            method="GET",
        )
        timeout = min(2.5, max(0.5, float(self.config.zotero_timeout or 2.0)))
        try:
            with _LOOPBACK_OPENER.open(req, timeout=timeout) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                return self._scrub_output(data) if isinstance(data, dict) else None
        except urllib.error.HTTPError as err:
            err.close()
            return None
        except (urllib.error.URLError, OSError, TimeoutError, ValueError):
            return None

    def _plugin_dir(self, plugin_id: str) -> Path | None:
        root = self._vault_root()
        if not root:
            return None
        d = root / self.config.obsidian_config_dir / "plugins" / plugin_id
        return d if d.is_dir() else None

    def _iter_markdown_files(self) -> list[tuple[str, Path]]:
        root = self._vault_root()
        if not root:
            return []
        cfg_dir = self.config.obsidian_config_dir
        found: list[tuple[str, Path]] = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _SKIP_WALK_DIRS and d != cfg_dir and d != ".obsidian"
            )
            for fn in sorted(filenames):
                if not fn.lower().endswith(".md"):
                    continue
                fp = Path(dirpath) / fn
                rel = str(fp.relative_to(root)).replace("\\", "/")
                if is_blocked_vault_path(rel, cfg_dir):
                    continue
                found.append((rel, fp))
        return found

    def inspect_suite_health(self) -> dict[str, Any]:
        root = self._vault_root()
        zot_suite = self._query_zotero_suite_loopback(limit=0)
        zot_plugins = zot_suite.get("plugins", []) if isinstance(zot_suite, dict) else []
        zot_running = bool(isinstance(zot_suite, dict) and zot_suite.get("zotero_running"))
        if not root:
            return self._scrub_output(
                {
                    "vault_configured": self.config.obsidian_vault_path is not None,
                    "vault_exists": False,
                    "enabled_count": len(zot_plugins) if isinstance(zot_plugins, list) else 0,
                    "plugins": [],
                    "zotero_running": zot_running,
                    "zotero_suite_plugins": zot_plugins if isinstance(zot_plugins, list) else [],
                    "zotero_data_dir_configured": self.config.zotero_data_dir is not None,
                }
            )
        enabled_raw = _read_json(root / self.config.obsidian_config_dir / "community-plugins.json")
        enabled_set = set(enabled_raw) if isinstance(enabled_raw, list) else set()
        plugins_out = []
        enabled_count = 0
        for pid, display_name, layer in SUITE_PLUGINS:
            pdir = self._plugin_dir(pid)
            manifest = _read_json(pdir / "manifest.json") if pdir else None
            installed = isinstance(manifest, dict)
            enabled = pid in enabled_set
            if enabled:
                enabled_count += 1
            plugins_out.append(
                {
                    "id": pid,
                    "name": display_name,
                    "layer": layer,
                    "installed": installed,
                    "enabled": enabled,
                    "version": manifest.get("version") if isinstance(manifest, dict) else None,
                }
            )
        return self._scrub_output(
            {
                "vault_configured": True,
                "vault_exists": True,
                "enabled_count": enabled_count,
                "installed_count": sum(1 for p in plugins_out if p["installed"]),
                "total_suite_plugins": len(SUITE_PLUGINS),
                "plugins": plugins_out,
                "zotero_running": zot_running,
                "zotero_suite_plugins": zot_plugins if isinstance(zot_plugins, list) else [],
                "zotero_data_dir_configured": self.config.zotero_data_dir is not None,
            }
        )

    def read_taxonomy_palette(self) -> dict[str, Any]:
        nt_dir = self._plugin_dir("taxonomy-notetaker")
        tt_dir = self._plugin_dir("taxonomy-pdf-triage")
        nt_data = _read_json(nt_dir / "data.json") if nt_dir else None
        tt_data = _read_json(tt_dir / "data.json") if tt_dir else None
        out: dict[str, Any] = {"source": None, "palette": {}}
        if isinstance(nt_data, dict):
            picked = {
                k: nt_data[k]
                for k in ("slots", "softSlot", "activePalettePreset")
                if k in nt_data
            }
            if picked:
                out["source"] = "taxonomy-notetaker"
                out["palette"] = picked
                return self._scrub_output(out)
        if isinstance(tt_data, dict) and "customTaxonomy" in tt_data:
            out["source"] = "taxonomy-pdf-triage"
            out["palette"] = {"customTaxonomy": tt_data["customTaxonomy"]}
            return self._scrub_output(out)
        zot_suite = self._query_zotero_suite_loopback(limit=1)
        if isinstance(zot_suite, dict) and isinstance(zot_suite.get("palette"), list) and zot_suite["palette"]:
            out["source"] = "zotero-loopback"
            out["palette"] = {"slots": zot_suite["palette"]}
        return self._scrub_output(out)

    def list_research_objectives(self) -> dict[str, Any]:
        tt_dir = self._plugin_dir("taxonomy-pdf-triage")
        tt_data = _read_json(tt_dir / "data.json") if tt_dir else None
        if isinstance(tt_data, dict):
            profiles = tt_data.get("researchProfiles") or []
            packs = tt_data.get("savedPacks") or []
            return self._scrub_output(
                {
                    "source": "taxonomy-pdf-triage",
                    "objectives": profiles if isinstance(profiles, list) else [],
                    "saved_packs": packs if isinstance(packs, list) else [],
                    "active_pack_id": tt_data.get("activeStudyPackId"),
                }
            )
        zot_suite = self._query_zotero_suite_loopback(limit=1)
        if isinstance(zot_suite, dict) and isinstance(zot_suite.get("objectives"), list):
            return self._scrub_output(
                {
                    "source": "zotero-loopback",
                    "objectives": zot_suite["objectives"],
                    "saved_packs": [],
                    "active_pack_id": None,
                }
            )
        return self._scrub_output({"source": None, "objectives": [], "saved_packs": [], "active_pack_id": None})

    def _scan_vault_coded_segments(self) -> list[dict[str, Any]]:
        segments: list[dict[str, Any]] = []
        seen_rels: set[str] = set()
        for rel, fp in self._iter_markdown_files():
            seen_rels.add(rel)
            try:
                st = fp.stat()
            except OSError:
                continue
            cached = self._seg_file_cache.get(rel)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                segments.extend(cached[2])
                continue
            try:
                raw = fp.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            file_segs: list[dict[str, Any]] = []
            low_raw = raw.lower()
            if "<mark" in low_raw or "<u " in low_raw or "==" in raw or "[!tnt-" in low_raw or "tzs-dot" in low_raw:
                _, body_off = _frontmatter_end(raw)
                fm_lines = raw[:body_off].count("\n")
                masked = _strip_fences_and_inline_code(raw[body_off:])
                # 1. Multi-line safe <mark> and <u> spans with attribute + trailing subcodes and slot co-retention
                claimed_mark_lines: set[int] = set()
                if "<mark" in low_raw or "<u " in low_raw:
                    cur_pos = 0
                    cur_line = 0
                    for mm in _MARK_OR_U_RE.finditer(masked):
                        tag_kind, attrs = mm.group(1).lower(), mm.group(2)
                        inner = _HTML_TAG_RE.sub("", mm.group(3)).replace("\n", " ").strip()
                        if not inner:
                            continue
                        cur_line += masked.count("\n", cur_pos, mm.start())
                        start_line_idx = cur_line
                        end_line_idx = start_line_idx + masked.count("\n", mm.start(), mm.end())
                        cur_pos = mm.start()
                        line_no = fm_lines + start_line_idx + 1
                        nl_pos = masked.find("\n", mm.end())
                        line_tail = masked[mm.end(): (nl_pos if nl_pos >= 0 else len(masked))][:160]
                        codes = _extract_codes_from_tail(f"{attrs} {line_tail}")
                        sm = _SLOT_DATA_RE.search(attrs) or _SLOT_CLS_RE.search(attrs)
                        slot_num = int(sm.group(1)) if sm else None
                        if not codes and slot_num is not None:
                            codes = [f"slot-{slot_num}"]
                        if not codes:
                            continue
                        for l_idx in range(start_line_idx, end_line_idx + 1):
                            claimed_mark_lines.add(l_idx)
                        seg_entry: dict[str, Any] = {
                            "doc": rel,
                            "line": line_no,
                            "text": inner,
                            "codes": codes,
                            "origin": "underline" if tag_kind == "u" else "mark",
                        }
                        if slot_num is not None:
                            seg_entry["slot"] = slot_num
                        file_segs.append(seg_entry)
                lines = masked.split("\n")
                idx = 0
                while idx < len(lines):
                    line = lines[idx]
                    line_no = fm_lines + idx + 1
                    # 2. Taxonomy [!tnt-1..9] callout blocks (skip duplicate tnt-callout emission if Pass 1 already extracted <mark>/<u> inside this block)
                    tnt_m = _TNT_CALLOUT_RE.match(line)
                    if tnt_m:
                        slot_num = int(tnt_m.group(1))
                        block_lines: list[str] = []
                        j = idx + 1
                        has_claimed_mark = idx in claimed_mark_lines
                        while j < len(lines) and _BLOCKQUOTE_LINE_RE.match(lines[j]):
                            if j in claimed_mark_lines:
                                has_claimed_mark = True
                            block_lines.append(_BLOCKQUOTE_STRIP_RE.sub("", lines[j]))
                            j += 1
                        if not has_claimed_mark:
                            joined_blk = " ".join(bl.strip() for bl in block_lines if bl.strip())
                            plain_blk = _HTML_TAG_RE.sub(" ", joined_blk).strip()
                            if plain_blk:
                                blk_codes = _extract_codes_from_tail(joined_blk) or [f"slot-{slot_num}"]
                                file_segs.append({
                                    "doc": rel,
                                    "line": line_no,
                                    "text": plain_blk[:360],
                                    "codes": blk_codes,
                                    "slot": slot_num,
                                    "origin": "tnt-callout",
                                })
                        idx = j
                        continue
                    # 3. Standalone ==highlight== #code/subcode
                    if "==" in line:
                        for hm in _EQ_HL_RE.finditer(line):
                            excerpt = hm.group(1).strip()
                            if not excerpt:
                                continue
                            tail = line[hm.end():hm.end() + 160]
                            next_hl = tail.find("==")
                            if next_hl >= 0:
                                tail = tail[:next_hl]
                            codes = _extract_codes_from_tail(tail)
                            if not codes:
                                continue
                            file_segs.append({"doc": rel, "line": line_no, "text": excerpt, "codes": codes, "origin": "highlight"})
                    # 4. Zotero Desk synced bullet (.tzs-dot) outside [!tnt-*] callouts
                    elif "tzs-dot" in line.lower():
                        dm = _TZS_DOT_RE.search(line)
                        plain_ln = _HTML_TAG_RE.sub(" ", line).lstrip("-* ").strip()
                        if plain_ln:
                            codes = _extract_codes_from_tail(line) or ["zotero-desk-highlight"]
                            file_segs.append({
                                "doc": rel,
                                "line": line_no,
                                "text": plain_ln[:360],
                                "codes": codes,
                                "hex": dm.group(1).upper() if dm else "",
                                "origin": "zotero-desk-dot",
                            })
                    idx += 1
            self._seg_file_cache[rel] = (st.st_mtime_ns, st.st_size, file_segs)
            segments.extend(file_segs)
        # Prune vanished paths from file cache (B2-W2-FA-59)
        for stale_key in [k for k in self._seg_file_cache if k not in seen_rels]:
            self._seg_file_cache.pop(stale_key, None)
        return segments

    def _normalize_zotero_loopback_segments(self, zot_segs: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not isinstance(zot_segs, list):
            return out
        for zs in zot_segs:
            if not isinstance(zs, dict) or not zs.get("text"):
                continue
            s_num = str(zs.get("slot") or "").strip()
            slot_int = int(s_num) if s_num.isdigit() and 1 <= int(s_num) <= 9 else None
            z_codes = [f"slot-{slot_int}"] if slot_int is not None else ["zotero-highlight"]
            entry: dict[str, Any] = {
                "doc": f"zotero://{zs.get('citekey') or zs.get('itemKey') or 'library'}",
                "line": int(zs["page"]) if str(zs.get("page") or "").isdigit() else 1,
                "page": zs.get("page"),
                "text": str(zs.get("text") or ""),
                "comment": str(zs.get("comment") or ""),
                "codes": z_codes,
                "origin": "zotero-pdf-annotation",
                "zotero_uri": zs.get("zoteroUri"),
            }
            if slot_int is not None:
                entry["slot"] = slot_int
            out.append(entry)
        return out

    def query_coded_segments(
        self,
        *,
        code: str | None = None,
        query: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        self._irb.ensure_valid()
        eff_limit = max(1, min(250, int(limit or 50)))
        want_code = (code or "").strip().lstrip("#").replace("::", "/").lower()
        want_q = (query or "").strip().lower()
        vault_segments = self._scan_vault_coded_segments()
        counts: dict[str, int] = {}
        filtered: list[dict[str, Any]] = []
        total_irb_hits = 0

        def _consume_segments(seg_list: list[dict[str, Any]]) -> None:
            nonlocal total_irb_hits
            for raw_seg in seg_list:
                # Scrub BEFORE filtering on want_q to prevent pre-scrub IRB search-oracle inference (B2-W2-FA-08)
                seg, seg_hits = self._scrub_output_with_stats(raw_seg)
                total_irb_hits += seg_hits
                seg_codes = seg.get("codes") or []
                for c in seg_codes:
                    counts[c] = counts.get(c, 0) + 1
                if seg.get("slot") is not None:
                    sk = f"slot-{seg['slot']}"
                    if sk not in seg_codes:
                        counts[sk] = counts.get(sk, 0) + 1
                if want_code:
                    slot_tag = f"slot-{seg['slot']}" if seg.get("slot") is not None else ""
                    matches_code = any(c.lower() == want_code or c.lower().startswith(want_code + "/") for c in seg_codes) or (slot_tag == want_code)
                    if not matches_code:
                        continue
                if want_q:
                    seg_txt = str(seg.get("text") or "").lower()
                    seg_doc = str(seg.get("doc") or "").lower()
                    seg_cmt = str(seg.get("comment") or "").lower()
                    if want_q not in seg_txt and want_q not in seg_doc and want_q not in seg_cmt:
                        continue
                filtered.append(seg)

        _consume_segments(vault_segments)

        # Gate Zotero loopback merge on POST-FILTER vault count < eff_limit (B2-W2-FA-59)
        if not self._vault_root() or len(filtered) < eff_limit:
            slot_hint = want_code.replace("slot-", "") if want_code.startswith("slot-") and want_code[5:].isdigit() else None
            # When IRB is active, avoid passing raw want_q over loopback query param as a pre-scrub oracle
            zot_q = None if self._irb.is_active else (want_q or None)
            zot_suite = self._query_zotero_suite_loopback(query=zot_q, slot=slot_hint, limit=eff_limit)
            zot_segs = zot_suite.get("coded_segments", []) if isinstance(zot_suite, dict) else []
            _consume_segments(self._normalize_zotero_loopback_segments(zot_segs))

        top_codes = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:30])
        return {
            "total": len(filtered),
            "returned": len(filtered[:eff_limit]),
            "irb_scrubbed": total_irb_hits > 0,
            "codes_summary": top_codes,
            "segments": filtered[:eff_limit],
        }

    def list_analytical_memos(
        self,
        *,
        code: str | None = None,
        query: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        self._irb.ensure_valid()
        eff_limit = max(1, min(200, int(limit or 50)))
        want_code = (code or "").strip().lstrip("#").replace("::", "/").lower()
        want_q = (query or "").strip().lower()
        memos: list[dict[str, Any]] = []
        seen_rels: set[str] = set()

        for rel, fp in self._iter_markdown_files():
            seen_rels.add(rel)
            try:
                st = fp.stat()
            except OSError:
                continue
            cached = self._memo_file_cache.get(rel)
            if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
                memos.extend(cached[2])
                continue
            try:
                raw = fp.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            file_memos: list[dict[str, Any]] = []
            low_raw = raw.lower()
            if "analytical-memo" in low_raw or "[!memo]" in low_raw:
                fm_raw, body_off = _frontmatter_end(raw)
                if fm_raw and _MEMO_FM_RE.search(fm_raw):
                    title_m = _MEMO_TITLE_RE.search(fm_raw)
                    codes_m = _MEMO_CODES_RE.search(fm_raw)
                    codes = [c.strip().strip("\"'") for c in (codes_m.group(1).split(",") if codes_m else []) if c.strip().strip("\"'")]
                    body = raw[body_off:].strip()
                    file_memos.append(
                        {
                            "kind": "standalone",
                            "doc": rel,
                            "line": 1,
                            "title": title_m.group(1).strip() if title_m else fp.stem,
                            "codes": codes,
                            "excerpt": body[:240],
                        }
                    )
                if "[!memo]" in low_raw:
                    lines = raw.split("\n")
                    for idx, line in enumerate(lines):
                        if "[!memo]" not in line.lower():
                            continue
                        cm = _MEMO_CALLOUT_RE.match(line)
                        if not cm:
                            continue
                        title = cm.group(1).strip() or "Inline analytical memo"
                        body_lines: list[str] = []
                        j = idx + 1
                        while j < len(lines) and _BLOCKQUOTE_LINE_RE.match(lines[j]):
                            body_lines.append(_BLOCKQUOTE_STRIP_RE.sub("", lines[j]))
                            j += 1
                        body_txt = "\n".join(body_lines).strip()
                        codes = _extract_codes_from_tail(f"{title} {body_txt}")
                        file_memos.append(
                            {
                                "kind": "callout",
                                "doc": rel,
                                "line": idx + 1,
                                "title": title,
                                "codes": codes,
                                "excerpt": body_txt[:240],
                            }
                        )
            self._memo_file_cache[rel] = (st.st_mtime_ns, st.st_size, file_memos)
            memos.extend(file_memos)

        for stale_key in [k for k in self._memo_file_cache if k not in seen_rels]:
            self._memo_file_cache.pop(stale_key, None)

        filtered = []
        irb_memo_total = 0
        for raw_m in memos:
            # Scrub BEFORE filtering on want_q to prevent pre-scrub search-oracle inference (B2-W2-FA-08)
            m, m_hits = self._scrub_output_with_stats(raw_m)
            irb_memo_total += m_hits
            if want_code and not any(c.lower() == want_code or c.lower().startswith(want_code + "/") for c in m.get("codes") or []):
                continue
            if want_q and want_q not in str(m.get("title") or "").lower() and want_q not in str(m.get("excerpt") or "").lower() and want_q not in str(m.get("doc") or "").lower():
                continue
            filtered.append(m)
        return {
            "total": len(filtered),
            "returned": len(filtered[:eff_limit]),
            "irb_scrubbed": irb_memo_total > 0,
            "memos": filtered[:eff_limit],
        }

    def _apply_irb_scrub(self, text: str) -> tuple[str, int]:
        return self._irb.scrub_text(text)

    def get_audit_trail(self, limit: int = 100) -> dict[str, Any]:
        """Read Qualitative Studio Lincoln & Guba reflexive audit trail entries (qs-ledger-v1)."""
        root = self._vault_root()
        if not root:
            return self._scrub_output({"vault_configured": False, "path": None, "total": 0, "entries": []})
        eff_limit = max(1, min(500, int(limit or 100)))
        candidates = [
            root / "Qualitative_Audit_Trail.md",
            root / "_Qualitative_Studio" / "Qualitative_Audit_Trail.md",
        ]
        found = next((p for p in candidates if p.is_file()), None)
        if found is None:
            for rel, fp in self._iter_markdown_files():
                if fp.name == "Qualitative_Audit_Trail.md":
                    found = fp
                    break
        if found is None:
            return self._scrub_output({"vault_configured": True, "path": None, "total": 0, "entries": []})
        raw = found.read_text(encoding="utf-8", errors="replace")
        entries: list[dict[str, Any]] = []
        for m in _QS_LEDGER_RE.finditer(raw):
            try:
                obj = json.loads(m.group(1))
                if isinstance(obj, dict):
                    entries.append(obj)
            except json.JSONDecodeError:
                continue
        rel_path = str(found.relative_to(root)).replace("\\", "/")
        raw_trail = {
            "vault_configured": True,
            "path": rel_path,
            "total": len(entries),
            "returned": len(entries[-eff_limit:]),
            "irb_scrubbed": False,
            "entries": entries[-eff_limit:],
        }
        scrubbed_trail, scrub_total = self._scrub_output_with_stats(raw_trail)
        scrubbed_trail["irb_scrubbed"] = scrub_total > 0
        return scrubbed_trail

    def get_provenance_summary(self) -> dict[str, Any]:
        root = self._vault_root()
        if not root:
            return self._scrub_output({"vault_configured": False, "manuscript_files": 0, "triage_reports": 0, "plugins": {}})
        manuscripts = root / "_Manuscripts"
        reports = root / "_Triage_Reports"
        ms_count = sum(1 for _ in manuscripts.rglob("*.md")) if manuscripts.is_dir() else 0
        rp_count = sum(1 for _ in reports.rglob("*.md")) if reports.is_dir() else 0
        return self._scrub_output(
            {
                "vault_configured": True,
                "manuscript_files": ms_count,
                "triage_reports": rp_count,
                "citation_provenance_installed": self._plugin_dir("citation-provenance") is not None,
                "evidence_loom_installed": self._plugin_dir("evidence-loom") is not None,
            }
        )

    def read_qdc_codebooks(self, max_files: int = 10) -> list[dict[str, Any]]:
        """Read-only REFI-QDA (.qdc) codebook inspection routed through fail-closed IRB scrub (B2-W2-XP-15)."""
        root = self._vault_root()
        if not root:
            return []
        self._irb.ensure_valid()
        out: list[dict[str, Any]] = []
        qda_dir = root / "_QDA_Exports"
        if not qda_dir.is_dir():
            return []
        for fp in sorted(qda_dir.glob("*.qdc"))[:max_files]:
            try:
                st = fp.stat()
                if st.st_size > 2 * 1024 * 1024:
                    continue
                raw_xml = fp.read_text(encoding="utf-8-sig", errors="replace")
                if "<!DOCTYPE" in raw_xml.upper() or "<!ENTITY" in raw_xml.upper():
                    continue
                tree = ET.fromstring(raw_xml)
            except (OSError, ET.ParseError):
                continue
            codes: list[dict[str, Any]] = []

            def _walk_codes(el: ET.Element, prefix: str = "") -> None:
                for child in el:
                    tag_local = child.tag.rsplit("}", 1)[-1]
                    if tag_local == "Code":
                        cname = (child.attrib.get("name") or "").strip()
                        cpath = f"{prefix}/{cname}" if (prefix and cname) else (cname or prefix)
                        if cname:
                            desc = ""
                            for sub in child:
                                if sub.tag.rsplit("}", 1)[-1] == "Description" and sub.text:
                                    desc = sub.text.strip()
                                    break
                            codes.append({
                                "path": cpath,
                                "guid": child.attrib.get("guid") or "",
                                "color": child.attrib.get("color") or "",
                                "description": desc,
                            })
                        _walk_codes(child, cpath)
                    else:
                        _walk_codes(child, prefix)

            _walk_codes(tree)
            out.append({
                "path": str(fp.relative_to(root)).replace("\\", "/"),
                "code_count": len(codes),
                "codes": codes[:200],
            })
        return self._scrub_output(out)

    def get_pipeline_cohesion_report(self) -> dict[str, Any]:
        """End-to-end L0->L5 scholarly pipeline telemetry across vault notes, 9-slot coding, memos, and provenance."""
        health = self.inspect_suite_health()
        palette = self.read_taxonomy_palette()
        objectives = self.list_research_objectives()
        memos = self.list_analytical_memos(limit=100)
        trail = self.get_audit_trail(limit=100)
        prov = self.get_provenance_summary()

        root = self._vault_root()
        lit_notes = 0
        sync_zoned_notes = 0
        provenance_audited_notes = 0
        visual_books = 0

        custom_fm_keys: dict[str, str] = {}
        if root:
            fm_cfg_path = root / ".obsidian" / "aporia-frontmatter-map.json"
            if fm_cfg_path.is_file():
                try:
                    raw_cfg = json.loads(fm_cfg_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("keys"), dict):
                        custom_fm_keys = {str(k): str(v).strip().lower() for k, v in raw_cfg["keys"].items() if v}
                except Exception:
                    custom_fm_keys = {}
        lit_tokens = tuple(dict.fromkeys([
            f"{custom_fm_keys.get('citekey', 'citekey')}:",
            f"{custom_fm_keys.get('zoteroKey', 'zotero-key')}:",
            "citekey:",
            "citationkey:",
            "citation-key:",
            "zotero-key:",
            "zotero_key:",
            "aporia_citekey:",
            "aporia_zotero_key:",
        ]))
        audit_tokens = tuple(dict.fromkeys([
            f"{custom_fm_keys.get('auditStatus', 'audit_status')}:",
            "audit_status:",
            "aporia_audit_status:",
            "tct_audit:",
        ]))
        if root:
            for rel, fp in self._iter_markdown_files():
                if rel.lower().endswith(".excalidraw.md"):
                    visual_books += 1
                    continue
                try:
                    head = fp.read_text(encoding="utf-8", errors="replace")[:8000]
                except OSError:
                    continue
                fm_raw, _ = _frontmatter_end(head)
                low_fm = fm_raw.lower()
                if any(tok in low_fm for tok in lit_tokens):
                    lit_notes += 1
                if "<!-- tnt_sync_start -->" in head.lower():
                    sync_zoned_notes += 1
                if any(tok in low_fm for tok in audit_tokens):
                    provenance_audited_notes += 1

        all_segs = self._scan_vault_coded_segments()
        if (not root or not all_segs) and health.get("zotero_running"):
            zot_suite = self._query_zotero_suite_loopback(limit=500)
            zot_segs = zot_suite.get("coded_segments", []) if isinstance(zot_suite, dict) else []
            all_segs.extend(self._normalize_zotero_loopback_segments(zot_segs))

        slot_distribution: dict[str, int] = {f"slot-{i}": 0 for i in range(1, 10)}
        origin_counts: dict[str, int] = {}
        l0_zotero_desk_highlights = 0
        l1_coded_segments = 0

        l15_qualitative_studio_segments = 0
        for seg in all_segs:
            origin = str(seg.get("origin") or "unknown")
            origin_counts[origin] = origin_counts.get(origin, 0) + 1
            if origin == "zotero-desk-dot":
                l0_zotero_desk_highlights += 1
            else:
                l1_coded_segments += 1
                if origin in ("highlight", "mark", "underline"):
                    l15_qualitative_studio_segments += 1
            seg_slots: set[int] = set()
            sn = seg.get("slot")
            if isinstance(sn, int) and 1 <= sn <= 9:
                seg_slots.add(sn)
            for c in seg.get("codes") or []:
                cl = str(c).strip().lower()
                if cl.startswith("slot-") and len(cl) == 6 and cl[5].isdigit():
                    n = int(cl[5])
                    if 1 <= n <= 9:
                        seg_slots.add(n)
            for n in seg_slots:
                slot_distribution[f"slot-{n}"] += 1

        active_slots_used = sum(1 for v in slot_distribution.values() if v > 0)
        stages_populated = sum([
            1 if lit_notes > 0 or sync_zoned_notes > 0 or l0_zotero_desk_highlights > 0 else 0,
            1 if l1_coded_segments > 0 else 0,
            1 if memos.get("total", 0) > 0 or trail.get("total", 0) > 0 else 0,
            1 if prov.get("triage_reports", 0) > 0 or len(objectives.get("objectives") or []) > 0 else 0,
            1 if visual_books > 0 else 0,
            1 if prov.get("manuscript_files", 0) > 0 else 0,
            1 if provenance_audited_notes > 0 else 0,
        ])
        qdc_codebooks = self.read_qdc_codebooks()
        return self._scrub_output(
            {
                "vault_configured": health.get("vault_configured", False),
                "enabled_plugins": health.get("enabled_count", 0),
                "total_suite_plugins": health.get("total_suite_plugins", 9),
                "zotero_running": health.get("zotero_running", False),
                "active_objectives_count": len(objectives.get("objectives") or []),
                "palette_source": palette.get("source"),
                "qdc_codebook_files": len(qdc_codebooks),
                "qdc_codebooks": qdc_codebooks,
                "pipeline_artifacts": {
                    "l0_literature_notes": lit_notes,
                    "l0_sync_zoned_notes": sync_zoned_notes,
                    "l0_zotero_desk_highlights": l0_zotero_desk_highlights,
                    "l1_coded_segments": l1_coded_segments,
                    "l1_notetaker_coded_segments": l1_coded_segments,
                    "l15_qualitative_studio_segments": l15_qualitative_studio_segments,
                    "l1_active_slots_used": active_slots_used,
                    "l15_analytical_memos": memos.get("total", 0),
                    "l15_audit_trail_entries": trail.get("total", 0),
                    "l2_triage_reports": prov.get("triage_reports", 0),
                    "l2_l3_visual_books": visual_books,
                    "l35_manuscript_files": prov.get("manuscript_files", 0),
                    "l4_provenance_audited_notes": provenance_audited_notes,
                },
                "segment_origins": origin_counts,
                "slot_distribution": slot_distribution,
                "stages_populated_out_of_7": stages_populated,
            }
        )

    def read_vault_note_safe(self, rel_path: str, max_chars: int = 25000) -> dict[str, Any]:
        root = self._vault_root()
        if not root:
            raise ValueError("OBSIDIAN_VAULT_PATH is not configured or does not exist.")
        if is_blocked_vault_path(rel_path, self.config.obsidian_config_dir):
            raise ValueError(f"Access blocked for protected path: {rel_path!r}")
        resolved = resolve_within_root(root, rel_path)
        if not resolved.is_file():
            raise ValueError(f"Note not found: {rel_path!r}")
        if resolved.suffix.lower() not in {".md", ".txt", ".csv", ".base"}:
            raise ValueError(f"Unsupported file extension for safe note read: {resolved.suffix!r}")
        text = resolved.read_text(encoding="utf-8", errors="replace")
        scrubbed_text, text_irb_hits = self._scrub_string(text)
        cap = max(500, min(100000, int(max_chars or 25000)))
        rel_clean = str(resolved.relative_to(root)).replace("\\", "/")
        scrubbed_path, path_irb_hits = self._scrub_string(rel_clean)
        total_irb_hits = text_irb_hits + path_irb_hits
        return self._scrub_output(
            {
                "path": scrubbed_path,
                "total_chars": len(scrubbed_text),
                "returned_chars": min(len(scrubbed_text), cap),
                "irb_scrubbed": total_irb_hits > 0,
                "irb_replacements": total_irb_hits,
                "text": scrubbed_text[:cap],
            }
        )

    def _scrub_chronicle_value(self, obj: Any) -> Any:
        return self._scrub_output(obj)

    def get_study_chronicle(
        self,
        study_id: str | None = None,
        level: str | None = None,
        study_path: str | None = None,
        include_history: bool = False,
    ) -> dict[str, Any]:
        level_filter: str | None = None
        if level is not None and str(level).strip() != "":
            level_filter = _normalize_chronicle_level_code(level)
            if level_filter is None:
                return self._scrub_output(
                    {
                        "error": f"Unknown level '{level}'. Valid levels are: {', '.join(_CHRONICLE_LEVEL_ORDER)}.",
                        "valid_levels": list(_CHRONICLE_LEVEL_ORDER),
                    }
                )

        root = self._vault_root()
        store_data: dict[str, Any] = {}
        chronicle_source: str | None = None
        chronicle_files: list[str] = []
        selected: dict[str, Any] | None = None
        plugin_search_order = (
            "taxonomy-pdf-triage",
            "atelier-organon",
            "taxonomy-zotero-sync",
            "citation-provenance",
        )
        if root:
            cfg_dir = root / self.config.obsidian_config_dir / "plugins"
            # 1. Primary: chronicle-history.json
            for pid in plugin_search_order:
                hist_path = cfg_dir / pid / "chronicle-history.json"
                if hist_path.is_file():
                    try:
                        parsed = json.loads(hist_path.read_text(encoding="utf-8", errors="replace"))
                        if isinstance(parsed, dict) and isinstance(parsed.get("studies"), dict) and parsed["studies"]:
                            store_data = parsed
                            chronicle_source = f"{pid}/chronicle-history.json"
                            break
                    except (OSError, json.JSONDecodeError):
                        pass

            # 2. Fallback: plugin data.json (studyChronicleStore)
            if not store_data:
                for pid in plugin_search_order:
                    data_path = cfg_dir / pid / "data.json"
                    if data_path.is_file():
                        try:
                            parsed_d = json.loads(data_path.read_text(encoding="utf-8", errors="replace"))
                            embedded = parsed_d.get("studyChronicleStore") if isinstance(parsed_d, dict) else None
                            if isinstance(embedded, dict) and isinstance(embedded.get("studies"), dict) and embedded["studies"]:
                                store_data = embedded
                                chronicle_source = f"{pid}/data.json"
                                break
                        except (OSError, json.JSONDecodeError):
                            pass

            chron_folder_name = str(
                (store_data.get("settings") or {}).get("chronicleVaultFolder") or "_Study_Chronicles"
            ).strip().strip("/") or "_Study_Chronicles"
            try:
                chron_folder = resolve_within_root(root, chron_folder_name)
            except ValueError:
                chron_folder = root / "_Study_Chronicles"
            if chron_folder.is_dir():
                for md in sorted(chron_folder.glob("*.md"))[:50]:
                    chronicle_files.append(str(md.relative_to(root)).replace("\\", "/"))

            if study_path:
                rel_clean = str(study_path).strip().lstrip("/")
                if not is_blocked_vault_path(rel_clean, self.config.obsidian_config_dir):
                    target_fp = resolve_within_root(root, rel_clean)
                    if target_fp.suffix.lower() != ".md":
                        raise ValueError("study_path must point to a Markdown (.md) file.")
                    if target_fp.is_file():
                        st_fp = target_fp.stat()
                        if st_fp.st_size > 2 * 1024 * 1024:
                            raise ValueError("study_path exceeds 2 MiB size limit.")
                        raw_md = target_fp.read_text(encoding="utf-8-sig", errors="replace")
                        sm = _CHRONICLE_STATE_RE.search(raw_md)
                        if sm:
                            try:
                                selected = json.loads(sm.group(1).replace(r"--\u003e", "-->"))
                                if isinstance(selected, dict):
                                    chronicle_source = "study_path"
                            except json.JSONDecodeError:
                                selected = None
                        if selected is None:
                            lvl_map: dict[str, Any] = {}
                            for lm in _CHRONICLE_LEVEL_RE.finditer(raw_md):
                                lcode = _normalize_chronicle_level_code(lm.group(1))
                                if not lcode:
                                    continue
                                try:
                                    lvl_map[lcode] = json.loads(lm.group(2).replace(r"--\u003e", "-->"))
                                except json.JSONDecodeError:
                                    pass
                            if lvl_map:
                                selected = {
                                    "studyId": target_fp.stem,
                                    "studyName": target_fp.stem,
                                    "updatedAt": "",
                                    "levels": lvl_map,
                                }
                                chronicle_source = "study_path"

        # 3. Fallback: Zotero Desktop loopback /aporia-atelier/suite -> study_chronicle
        if selected is None and not (isinstance(store_data.get("studies"), dict) and store_data["studies"]):
            zot_suite = self._query_zotero_suite_loopback(limit=0)
            z_chron = zot_suite.get("study_chronicle") if isinstance(zot_suite, dict) else None
            if isinstance(z_chron, dict) and z_chron.get("enabled") is not False:
                if isinstance(z_chron.get("studies"), dict) and z_chron["studies"]:
                    store_data = z_chron
                    chronicle_source = "zotero-loopback"
                elif isinstance(z_chron.get("chronicle"), dict):
                    cur = z_chron["chronicle"]
                    sid = str(cur.get("studyId") or z_chron.get("studyId") or "zotero-active-study")
                    store_data = {
                        "activeStudyId": sid,
                        "studies": {sid: cur},
                        "runHistory": z_chron.get("runHistory") if isinstance(z_chron.get("runHistory"), list) else [],
                    }
                    chronicle_source = "zotero-loopback"
                elif isinstance(z_chron.get("levels"), dict):
                    sid = str(z_chron.get("studyId") or "zotero-active-study")
                    store_data = {
                        "activeStudyId": sid,
                        "studies": {sid: z_chron},
                        "runHistory": z_chron.get("runHistory") if isinstance(z_chron.get("runHistory"), list) else [],
                    }
                    chronicle_source = "zotero-loopback"

        studies = store_data.get("studies") if isinstance(store_data.get("studies"), dict) else {}
        active_id = str(store_data.get("activeStudyId") or "")
        target_id = str(study_id or active_id or (next(iter(studies.keys()), "")))
        if selected is None and isinstance(studies, dict):
            selected = studies.get(target_id)

        raw_levels = selected.get("levels") if isinstance(selected, dict) and isinstance(selected.get("levels"), dict) else {}
        traffic_lights = _compute_chronicle_traffic_lights_py(raw_levels) if raw_levels else None

        filtered_levels: dict[str, Any] = {}
        for code, lv in raw_levels.items():
            if not isinstance(lv, dict):
                continue
            norm_code = _normalize_chronicle_level_code(str(code)) or str(code)
            if level_filter and norm_code != level_filter:
                continue
            filtered_levels[norm_code] = {
                "levelCode": norm_code,
                "hasRun": bool(lv.get("hasRun")),
                "runId": lv.get("runId") or "",
                "runAt": lv.get("runAt") or "",
                "headline": str(lv.get("headline") or ""),
                "metrics": lv.get("metrics") or {},
                "highlights": lv.get("highlights") or [],
                "artifacts": lv.get("artifacts") or [],
                "notes": str(lv.get("notes") or ""),
                "pinned": bool(lv.get("pinned")),
                "staleReason": str(lv.get("staleReason") or ""),
            }

        result: dict[str, Any] = {
            "vault_configured": bool(root),
            "source": chronicle_source,
            "active_study_id": active_id,
            "inspecting_mode": bool(store_data.get("inspectingMode")),
            "level_filter": level_filter,
            "stored_studies_count": len(studies) if isinstance(studies, dict) else 0,
            "stored_study_ids": list(studies.keys()) if isinstance(studies, dict) else [],
            "vault_chronicle_markdown_files": chronicle_files,
            "traffic_lights": traffic_lights,
            "study": {
                "studyId": selected.get("studyId") if isinstance(selected, dict) else target_id,
                "studyName": selected.get("studyName") if isinstance(selected, dict) else "",
                "updatedAt": selected.get("updatedAt") if isinstance(selected, dict) else "",
                "cohort": selected.get("cohort") if isinstance(selected, dict) else {},
                "levels": filtered_levels,
            }
            if isinstance(selected, dict)
            else None,
        }

        if include_history:
            raw_hist = store_data.get("runHistory") if isinstance(store_data.get("runHistory"), list) else []
            out_hist: list[dict[str, Any]] = []
            for entry in raw_hist[:100]:
                if not isinstance(entry, dict):
                    continue
                e_lvl = _normalize_chronicle_level_code(str(entry.get("levelCode") or "")) or str(entry.get("levelCode") or "")
                if level_filter and e_lvl != level_filter:
                    continue
                if study_id and str(entry.get("studyId") or "") != str(study_id):
                    continue
                out_hist.append(
                    {
                        "runId": entry.get("runId") or "",
                        "studyId": entry.get("studyId") or "",
                        "studyName": entry.get("studyName") or "",
                        "levelCode": e_lvl,
                        "runAt": entry.get("runAt") or "",
                        "pinned": bool(entry.get("pinned")),
                        "headline": str(entry.get("headline") or ""),
                    }
                )
            result["run_history"] = out_hist

        return self._scrub_output(result)
