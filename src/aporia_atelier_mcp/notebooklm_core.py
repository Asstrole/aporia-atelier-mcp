"""Citation-anchored NotebookLM packet compiler, delta ledger, and task inbox (stdlib only)."""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import AporiaConfig, resolve_within_root
from .suite_intel import VaultIRBScrubber
from .zotero_client import (
    ZoteroClient,
    ZoteroError,
    _validate_zotero_key,
    creators_str,
    markdown_to_zotero_html,
    strip_html,
    year_of,
)

_CITEKEY_RE = re.compile(r"(?<![A-Za-z0-9_.])@([A-Za-z][A-Za-z0-9_.:-]*)")


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _slug(text: str, max_len: int = 40) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (text or "packet").strip()).strip("_.")
    return (s or "packet")[:max_len]


def inject_page_anchors(text: str, citekey: str) -> str:
    """Inject explicit [p. X | @citekey] markers into extracted PDF/document text."""
    if not text:
        return ""
    ck = citekey.lstrip("@")
    if "\f" in text:
        pages = text.split("\f")
        parts: list[str] = []
        for idx, page in enumerate(pages, start=1):
            cleaned = re.sub(r"\n{3,}", "\n\n", page.strip())
            if cleaned:
                parts.append(f"[p. {idx} | @{ck}]\n{cleaned}")
        return "\n\n".join(parts)
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    return f"[Source Text | @{ck}]\n{cleaned}"


def extract_notebook_id(notebook_url_or_id: str) -> str:
    raw = (notebook_url_or_id or "").strip()
    m = re.search(r"/notebook/([A-Za-z0-9_-]+)", raw)
    return m.group(1) if m else raw


def extract_citekey_tokens(text: str) -> list[str]:
    return list(dict.fromkeys(_CITEKEY_RE.findall(text or "")))


class NotebookLMService:
    """Stateless-friendly NotebookLM compiler & ledger backed by config.data_dir."""

    def __init__(self, client: ZoteroClient, config: AporiaConfig) -> None:
        self.client = client
        self.config = config
        self._lock = threading.Lock()
        self._irb = VaultIRBScrubber(config.obsidian_vault_path)

    def _require_writes(self) -> None:
        if not self.config.allow_writes:
            raise ZoteroError("Write tools are disabled (APORIA_MCP_ALLOW_WRITES=0).")

    def _ensure_dirs(self) -> None:
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.config.packets_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _read_json(path: Path, default: Any) -> Any:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return default

    def _write_json_atomic(self, path: Path, data: Any) -> None:
        self._ensure_dirs()
        tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)

    def get_zotero_selection(self) -> dict[str, Any]:
        last_status: int | None = None
        for path in ("/aporia-atelier/selection", "/antigravity/selection"):
            url = f"{self.client.base}{path}"
            try:
                status, _, body = self.client.request("GET", url, timeout=3.0)
            except ZoteroError as err:
                return {"plugin_active": False, "zotero_running": False, "items": [], "collection": None, "error": str(err)}
            last_status = status
            if status == 200:
                try:
                    data = json.loads(body.decode("utf-8"))
                    data.setdefault("plugin_active", True)
                    data.setdefault("zotero_running", True)
                    return data
                except ValueError as err:
                    return {"plugin_active": False, "zotero_running": True, "items": [], "collection": None, "error": str(err)}
        return {
            "plugin_active": False,
            "zotero_running": True,
            "items": [],
            "collection": None,
            "http_status": last_status,
        }

    def _extract_fulltext_with_pages(self, key: str, max_chars: int = 250000) -> tuple[str, str, list[str]]:
        clean_key = _validate_zotero_key(key, "key")
        atts = self.client.attachments_for(clean_key)
        pdf_paths: list[str] = []
        for att in atts:
            att_k = _validate_zotero_key(att["key"], "attachment_key")
            p = self.client.file_path(att_k)
            if p and os.path.exists(p) and att["data"].get("contentType") == "application/pdf":
                pdf_paths.append(p)
        if pdf_paths and shutil.which("pdftotext"):
            for p in pdf_paths:
                proc = subprocess.run(
                    ["pdftotext", "-layout", "--", p, "-"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout[:max_chars], "pdftotext", pdf_paths
        for att in atts:
            att_k = _validate_zotero_key(att["key"], "attachment_key")
            try:
                ft, _ = self.client.api_get(f"items/{att_k}/fulltext")
                if ft and ft.get("content"):
                    return ft["content"][:max_chars], "zotero-index", pdf_paths
            except ZoteroError:
                pass
        return "", "none", pdf_paths

    def _fingerprint(self, raw_item: dict[str, Any], annotations: list[dict[str, Any]], notes: list[dict[str, Any]], fulltext: str) -> str:
        payload = {
            "key": raw_item.get("key"),
            "version": raw_item.get("version"),
            "modified": raw_item.get("data", {}).get("dateModified"),
            "annotations": [(a.get("key"), a.get("page"), a.get("text"), a.get("comment")) for a in annotations],
            "notes": [(n.get("key"), n.get("dateModified")) for n in notes],
            "ft_len": len(fulltext),
            "ft_head": fulltext[:256],
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]

    def compile_item(
        self,
        key: str,
        *,
        include_fulltext: bool = True,
        include_annotations: bool = True,
        include_notes: bool = True,
    ) -> dict[str, Any]:
        self._irb.ensure_valid()
        key = _validate_zotero_key(key, "key")
        item, _ = self.client.api_get(f"items/{key}", {"include": "data,citation,bib", "style": "apa"})
        d, m = item.get("data", {}), item.get("meta", {})
        ck = self.client.citekeys([key]).get(key) or key
        raw_title = d.get("title") or key
        raw_authors = creators_str(d.get("creators", []))
        year = year_of(d, m)
        ann_res = self.client.get_annotations({"key": key}) if include_annotations else {"annotations": []}
        anns = ann_res.get("annotations", [])
        notes = self.client.get_notes({"key": key}) if include_notes else []
        ft_raw, ft_src, pdf_paths = self._extract_fulltext_with_pages(key) if include_fulltext else ("", "skipped", [])
        fp = self._fingerprint(item, anns, notes, ft_raw)

        irb_hits = 0

        def _scrub(val: str) -> str:
            nonlocal irb_hits
            sc, n = self._irb.scrub_text(val)
            irb_hits += n
            return sc

        title = _scrub(raw_title)
        authors = _scrub(raw_authors)

        lines = [
            f"## {title} (@{ck})",
            "",
            f"- **Citekey:** @{ck}",
            f"- **Zotero Key:** {key}",
            f"- **Authors:** {authors}",
        ]
        if year:
            lines.append(f"- **Year:** {year}")
        if d.get("DOI"):
            lines.append(f"- **DOI:** {_scrub(str(d['DOI']))}")
        if item.get("bib"):
            lines.append(f"- **Reference:** {_scrub(strip_html(item['bib']))}")
        if d.get("abstractNote"):
            lines.extend(["", f"### Abstract (@{ck})", "", _scrub(d["abstractNote"].strip())])
        if anns:
            lines.extend(["", f"### Highlights & Annotations (@{ck})", ""])
            for ann in anns:
                pg = ann.get("page") or "?"
                txt = _scrub((ann.get("text") or "").strip())
                cmt = _scrub((ann.get("comment") or "").strip())
                if txt:
                    lines.append(f"> [p. {pg} | @{ck}] {txt}")
                if cmt:
                    lines.append(f"- Note [p. {pg} | @{ck}]: {cmt}")
        if notes:
            lines.extend(["", f"### Research Notes (@{ck})", ""])
            for n in notes:
                if n.get("text"):
                    lines.append(_scrub(n["text"].strip()))
                    lines.append("")
        if ft_raw:
            lines.extend(["", f"### Full Text (@{ck})", "", inject_page_anchors(_scrub(ft_raw), ck)])

        markdown = _scrub("\n".join(lines).strip() + "\n")
        return {
            "key": key,
            "citekey": ck,
            "title": title,
            "authors": authors,
            "year": year,
            "fingerprint": fp,
            "word_count": len(markdown.split()),
            "fulltext_source": ft_src,
            "annotation_count": len(anns),
            "note_count": len(notes),
            "pdf_paths": pdf_paths,
            "irb_scrubbed": irb_hits > 0,
            "irb_replacements": irb_hits,
            "markdown": markdown,
        }

    def resolve_collection_keys(self, collection: str) -> list[str]:
        col_key = _validate_zotero_key(collection, "collection")
        keys: list[str] = []
        start = 0
        while True:
            page, _ = self.client.api_get(
                f"collections/{col_key}/items/top",
                {"limit": 100, "start": start, "itemType": "-attachment"},
            )
            keys.extend(i["key"] for i in page)
            if len(page) < 100:
                break
            start += 100
        return keys

    def resolve_target_keys(
        self,
        *,
        keys: list[str] | None = None,
        collection: str | None = None,
        query: str | None = None,
        tag: str | None = None,
    ) -> list[str]:
        if keys:
            return list(dict.fromkeys(_validate_zotero_key(k, "key") for k in keys if k and str(k).strip()))
        if collection:
            return self.resolve_collection_keys(collection)
        if query or tag:
            res = self.client.search({"query": query, "tag": tag, "limit": 100})
            return [r["key"] for r in res.get("results", [])]
        return []

    def compile_packet(
        self,
        *,
        keys: list[str] | None = None,
        collection: str | None = None,
        query: str | None = None,
        tag: str | None = None,
        bundle_mode: str = "merged",
        max_words_per_bundle: int = 350000,
        copy_pdfs: bool = True,
        stage_dir: str | None = None,
        include_fulltext: bool = True,
        include_annotations: bool = True,
        include_notes: bool = True,
        return_markdown: bool = False,
        packet_name: str | None = None,
        precompiled: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        self._require_writes()
        self._irb.ensure_valid()
        irb_active = self._irb.is_active
        self._ensure_dirs()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        raw_pkt_base = str(packet_name or collection or "packet")
        if irb_active:
            raw_pkt_base, _ = self._irb.scrub_text(raw_pkt_base)
        pkt_id = f"{_slug(raw_pkt_base)}_{stamp}"
        if stage_dir:
            out_dir = resolve_within_root(self.config.packets_dir, stage_dir)
        else:
            out_dir = self.config.packets_dir / pkt_id

        target_keys = self.resolve_target_keys(keys=keys, collection=collection, query=query, tag=tag)
        if not target_keys:
            raise ZoteroError("No matching Zotero items found to compile.")

        pre_map = precompiled or {}
        compiled_raw = [
            pre_map[k]
            if k in pre_map
            else self.compile_item(
                k,
                include_fulltext=include_fulltext,
                include_annotations=include_annotations,
                include_notes=include_notes,
            )
            for k in target_keys
        ]
        # Ensure precompiled/injected items are also scrubbed before writing to disk
        compiled: list[dict[str, Any]] = []
        total_irb_hits = 0
        for item in compiled_raw:
            cloned = dict(item)
            item_hits = int(cloned.get("irb_replacements") or 0)
            sc_title, n_t = self._irb.scrub_text(str(cloned.get("title") or ""))
            sc_md, n_m = self._irb.scrub_text(str(cloned.get("markdown") or ""))
            sc_ck, n_c = self._irb.scrub_text(str(cloned.get("citekey") or ""))
            cloned["title"] = sc_title
            cloned["markdown"] = sc_md
            cloned["citekey"] = sc_ck
            cloned["word_count"] = len(sc_md.split())
            item_hits += n_t + n_m + n_c
            total_irb_hits += item_hits
            compiled.append(cloned)

        out_dir.mkdir(parents=True, exist_ok=True)

        bundles: list[dict[str, Any]] = []
        combined_md_parts: list[str] = []

        if bundle_mode == "per_item":
            for item in compiled:
                fn = out_dir / f"{_slug(item['citekey'], 48)}.md"
                fn.write_text(item["markdown"], encoding="utf-8")
                bundles.append({"path": str(fn), "words": item["word_count"], "citekeys": [item["citekey"]]})
                combined_md_parts.append(item["markdown"])
        else:
            cur_parts: list[str] = []
            cur_cks: list[str] = []
            cur_words = 0
            b_idx = 1
            for item in compiled:
                if cur_parts and cur_words + item["word_count"] > max(1000, max_words_per_bundle):
                    fn = out_dir / f"{pkt_id}_part{b_idx:02d}.md"
                    txt = "\n\n---\n\n".join(cur_parts) + "\n"
                    fn.write_text(txt, encoding="utf-8")
                    bundles.append({"path": str(fn), "words": cur_words, "citekeys": list(cur_cks)})
                    b_idx += 1
                    cur_parts, cur_cks, cur_words = [], [], 0
                cur_parts.append(item["markdown"])
                cur_cks.append(item["citekey"])
                cur_words += item["word_count"]
                combined_md_parts.append(item["markdown"])
            if cur_parts:
                fn = out_dir / f"{pkt_id}_part{b_idx:02d}.md"
                txt = "\n\n---\n\n".join(cur_parts) + "\n"
                fn.write_text(txt, encoding="utf-8")
                bundles.append({"path": str(fn), "words": cur_words, "citekeys": list(cur_cks)})

        copied_pdfs: list[str] = []
        pdfs_blocked_by_irb = False
        if copy_pdfs and irb_active:
            pdfs_blocked_by_irb = True
        elif copy_pdfs:
            pdf_dir = out_dir / "pdfs"
            for item in compiled:
                for p in item["pdf_paths"]:
                    src = Path(p)
                    if src.is_file():
                        pdf_dir.mkdir(parents=True, exist_ok=True)
                        dst = pdf_dir / f"{_slug(item['citekey'], 40)}_{src.name}"
                        shutil.copy2(src, dst)
                        copied_pdfs.append(str(dst))

        result: dict[str, Any] = {
            "packet_id": pkt_id,
            "output_dir": str(out_dir),
            "item_count": len(compiled),
            "irb_scrubbed": total_irb_hits > 0,
            "irb_replacements": total_irb_hits,
            "pdfs_blocked_by_irb_shield": pdfs_blocked_by_irb,
            "bundles": bundles,
            "copied_pdfs": copied_pdfs,
            "citekey_map": {i["citekey"]: i["key"] for i in compiled},
            "items": [
                {
                    "key": i["key"],
                    "citekey": i["citekey"],
                    "title": i["title"],
                    "fingerprint": i["fingerprint"],
                    "word_count": i["word_count"],
                }
                for i in compiled
            ],
        }
        if return_markdown:
            result["combined_markdown"] = "\n\n---\n\n".join(combined_md_parts)
        return result

    # -------------------------------------------------------------- ledger
    def get_ledger(self) -> dict[str, Any]:
        return self._read_json(self.config.ledger_file, {"schema_version": 1, "notebooks": {}})

    def _save_ledger(self, ledger: dict[str, Any]) -> None:
        self._write_json_atomic(self.config.ledger_file, ledger)

    def link_notebook(
        self,
        *,
        notebook_url: str,
        title: str | None = None,
        collection: str | None = None,
        keys: list[str] | None = None,
        mark_synced: bool = False,
    ) -> dict[str, Any]:
        self._require_writes()
        clean_col = _validate_zotero_key(collection, "collection") if collection else None
        clean_keys = [_validate_zotero_key(k, "key") for k in keys] if keys else None
        nid = extract_notebook_id(notebook_url)
        with self._lock:
            ledger = self.get_ledger()
            nb = ledger["notebooks"].setdefault(
                nid,
                {"id": nid, "url": notebook_url, "title": title or nid, "collection": clean_col, "synced_items": {}},
            )
            if title:
                nb["title"] = title
            if clean_col:
                nb["collection"] = clean_col
            if mark_synced and clean_keys:
                now = _now_iso()
                for k in clean_keys:
                    nb["synced_items"][k] = {"synced_at": now}
            nb["updated_at"] = _now_iso()
            self._save_ledger(ledger)
            return nb

    def record_synced_items(
        self,
        notebook_url: str,
        items: list[dict[str, Any]],
        *,
        collection: str | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        self._require_writes()
        nid = extract_notebook_id(notebook_url)
        now = _now_iso()
        with self._lock:
            ledger = self.get_ledger()
            nb = ledger["notebooks"].setdefault(
                nid,
                {"id": nid, "url": notebook_url, "title": title or nid, "collection": collection, "synced_items": {}},
            )
            for it in items:
                nb["synced_items"][it["key"]] = {
                    "fingerprint": it.get("fingerprint", ""),
                    "citekey": it.get("citekey", ""),
                    "synced_at": now,
                }
            nb["updated_at"] = now
            self._save_ledger(ledger)
            return nb

    def item_sync_status(self, key: str) -> dict[str, Any]:
        clean_key = _validate_zotero_key(key, "key")
        ledger = self.get_ledger()
        matches = []
        for nid, nb in ledger.get("notebooks", {}).items():
            rec = nb.get("synced_items", {}).get(clean_key)
            if rec:
                matches.append({"notebook_id": nid, "title": nb.get("title"), **rec})
        return {"key": clean_key, "synced_notebooks": matches}

    def compute_delta(
        self,
        *,
        notebook_url_or_id: str,
        collection: str | None = None,
        keys: list[str] | None = None,
        compile_if_changes: bool = True,
        mark_synced: bool = False,
        bundle_mode: str = "merged",
        copy_pdfs: bool = True,
        stage_dir: str | None = None,
        include_fulltext: bool = True,
        include_annotations: bool = True,
        include_notes: bool = True,
        return_markdown: bool = False,
    ) -> dict[str, Any]:
        if compile_if_changes or mark_synced:
            self._require_writes()
        self._irb.ensure_valid()
        nid = extract_notebook_id(notebook_url_or_id)
        ledger = self.get_ledger()
        nb = ledger.get("notebooks", {}).get(nid, {})
        synced = nb.get("synced_items", {})
        target_keys = self.resolve_target_keys(keys=keys, collection=collection or nb.get("collection"))

        new_keys: list[str] = []
        updated_keys: list[str] = []
        unchanged_keys: list[str] = []
        compiled_by_key: dict[str, dict[str, Any]] = {}
        for k in target_keys:
            comp = self.compile_item(
                k,
                include_fulltext=include_fulltext,
                include_annotations=include_annotations,
                include_notes=include_notes,
            )
            compiled_by_key[k] = comp
            prev = synced.get(k)
            if not prev:
                new_keys.append(k)
            elif prev.get("fingerprint") != comp["fingerprint"]:
                updated_keys.append(k)
            else:
                unchanged_keys.append(k)

        changed = new_keys + updated_keys
        packet = None
        if changed and compile_if_changes:
            packet = self.compile_packet(
                keys=changed,
                bundle_mode=bundle_mode,
                copy_pdfs=copy_pdfs,
                stage_dir=stage_dir,
                include_fulltext=include_fulltext,
                include_annotations=include_annotations,
                include_notes=include_notes,
                return_markdown=return_markdown,
                packet_name=f"delta_{nid}",
                precompiled=compiled_by_key,
            )
            if mark_synced:
                self.record_synced_items(notebook_url_or_id, packet["items"], collection=collection)
        return {
            "notebook_id": nid,
            "new_keys": new_keys,
            "updated_keys": updated_keys,
            "unchanged_keys": unchanged_keys,
            "packet": packet,
        }

    # ------------------------------------------------------------ citekeys
    def resolve_citekeys(self, tokens_or_text: str | list[str]) -> list[dict[str, Any]]:
        tokens = (
            extract_citekey_tokens(tokens_or_text)
            if isinstance(tokens_or_text, str)
            else [t.lstrip("@").strip() for t in tokens_or_text if t]
        )
        out: list[dict[str, Any]] = []
        for tok in dict.fromkeys(tokens):
            try:
                item = self.client.get_by_citekey({"citekey": tok})
                key = item.get("key")
                out.append(
                    {
                        "citekey": tok,
                        "key": key,
                        "title": item.get("title"),
                        "uri": f"zotero://select/library/items/{key}" if key else None,
                        "found": True,
                    }
                )
            except ZoteroError:
                out.append({"citekey": tok, "key": None, "found": False})
        return out

    def save_synthesis_to_zotero(
        self,
        *,
        content: str,
        title: str | None = None,
        notebook_url: str | None = None,
        parent_key: str | None = None,
        collection: str | None = None,
        auto_link_cited: bool = True,
        extra_tags: list[str] | None = None,
    ) -> dict[str, Any]:
        self._require_writes()
        body_html = markdown_to_zotero_html(content)
        cited_info: list[dict[str, Any]] = []
        if auto_link_cited:
            cited_info = [r for r in self.resolve_citekeys(content) if r.get("found")]
            for r in cited_info:
                ck = r["citekey"]
                uri = r["uri"]
                body_html = re.sub(
                    rf"(?<![A-Za-z0-9_.])@{re.escape(ck)}\b",
                    f'<a href="{html.escape(uri)}">@{html.escape(ck)}</a>',
                    body_html,
                )
        header = f"<h2>{html.escape(title or 'NotebookLM Synthesis')}</h2>"
        prov = f"<p><em>Captured: {_now_iso()}" + (f" · Source: {html.escape(notebook_url)}" if notebook_url else "") + "</em></p>"
        full_html = f'<div data-schema-version="9">{header}{prov}{body_html}</div>'
        tags = list(dict.fromkeys(["notebooklm", *(extra_tags or [])]))
        res = self.client.create_note(
            {"content": full_html, "parent_key": parent_key, "collection": collection, "tags": tags}
        )
        return {"result": res, "linked_citations": cited_info}

    # ------------------------------------------------------------- prompts
    def build_prompt(
        self,
        *,
        template_id: str = "synthesis_matrix",
        keys: list[str] | None = None,
        collection: str | None = None,
        custom_topic: str | None = None,
    ) -> dict[str, Any]:
        topic = (custom_topic or "the core research question").strip()
        target_keys = self.resolve_target_keys(keys=keys, collection=collection)
        ck_map = self.client.citekeys(target_keys) if target_keys else {}
        ck_list = [f"@{ck_map.get(k, k)}" for k in target_keys]
        scope_line = f"Sources in scope: {', '.join(ck_list)}" if ck_list else "Cite every claim using [p. X | @citekey]."

        templates = {
            "synthesis_matrix": (
                f"Build a thematic synthesis matrix for {topic}. Include columns for Source [p. X | @citekey], "
                "Theoretical Lens, Method/Design, Key Findings, and Limitations. Quote verbatim where exact wording matters."
            ),
            "contradictions": (
                f"Identify direct contradictions, methodological disagreements, and tension points regarding {topic}. "
                "Cite opposing passages with [p. X | @citekey] markers and explain what accounts for the divergence."
            ),
            "literature_review": (
                f"Draft a grounded literature review outline on {topic}, organizing sources into converging debates, "
                "methodological evolution, and unresolved gaps. Attach [p. X | @citekey] to every factual claim."
            ),
            "research_gaps": (
                f"Analyze what remains under-examined, under-theorized, or empirically missing about {topic}. "
                "Anchor every gap claim to what the uploaded sources explicitly state with [p. X | @citekey]."
            ),
            "audio_overview_steering": (
                f"Focus the audio discussion on {topic}. Highlight key empirical contrasts, define core terms accurately, "
                "and distinguish strong evidence from tentative claims using author-year citations."
            ),
        }
        prompt_text = templates.get(template_id, templates["synthesis_matrix"]) + "\n\n" + scope_line
        out, _ = self._irb.scrub_value({"template_id": template_id, "topic": topic, "citekeys": ck_list, "prompt": prompt_text})
        return out

    # --------------------------------------------------------------- inbox
    def list_inbox(self, status: str | None = "pending") -> list[dict[str, Any]]:
        data = self._read_json(self.config.inbox_file, {"items": []})
        items = data.get("items", [])
        if not status or status == "all":
            return items
        return [i for i in items if i.get("status") == status]

    def add_to_inbox(
        self,
        *,
        title: str,
        content: str = "",
        kind: str = "verify_synthesis",
        notebook_url: str | None = None,
        keys: list[str] | None = None,
        collection: str | None = None,
    ) -> dict[str, Any]:
        self._require_writes()
        with self._lock:
            data = self._read_json(self.config.inbox_file, {"items": []})
            entry = {
                "id": uuid.uuid4().hex[:12],
                "title": title,
                "content": content,
                "kind": kind,
                "notebook_url": notebook_url,
                "keys": keys or [],
                "collection": collection,
                "status": "pending",
                "created_at": _now_iso(),
            }
            data.setdefault("items", []).append(entry)
            self._write_json_atomic(self.config.inbox_file, data)
            return entry

    def resolve_inbox_item(self, item_id: str, resolution_note: str | None = None) -> dict[str, Any]:
        self._require_writes()
        with self._lock:
            data = self._read_json(self.config.inbox_file, {"items": []})
            for item in data.get("items", []):
                if item.get("id") == item_id:
                    item["status"] = "resolved"
                    item["resolved_at"] = _now_iso()
                    if resolution_note:
                        item["resolution_note"] = resolution_note
                    self._write_json_atomic(self.config.inbox_file, data)
                    return item
            raise ZoteroError(f"Inbox item not found: {item_id}")
