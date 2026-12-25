"""JSON-RPC 2.0 MCP server (stdio) exposing 33 Zotero, NotebookLM & Suite tools plus 6 scholarly prompts."""
from __future__ import annotations

import json
import sys
from typing import Any, Callable, TextIO

from . import SERVER_NAME, __version__
from .config import AporiaConfig
from .notebooklm_core import NotebookLMService
from .suite_intel import SuiteIntelligence
from .zotero_client import ZoteroClient, ZoteroError

STR: dict[str, Any] = {"type": "string"}
KEYS: dict[str, Any] = {"type": "array", "items": {"type": "string"}, "description": "Zotero item keys (8 chars)"}


def _schema(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props}


ToolTuple = tuple[Callable[[dict[str, Any]], Any], str, dict[str, Any], list[str], bool]


class AporiaMCPServer:
    """Self-contained MCP server handling stdio JSON-RPC 2.0 messages."""

    def __init__(self, config: AporiaConfig | None = None) -> None:
        self.config = config or AporiaConfig.from_env()
        self.zotero = ZoteroClient(self.config)
        self.nlm = NotebookLMService(self.zotero, self.config)
        self.suite = SuiteIntelligence(self.config)
        self.tools: dict[str, ToolTuple] = self._build_tools()

    def _build_tools(self) -> dict[str, ToolTuple]:
        z, n, s = self.zotero, self.nlm, self.suite
        return {
            # --- Zotero Library (16) ---
            "search": (
                z.search,
                "Search the local Zotero library (with read-only zotero.sqlite offline fallback when ZOTERO_DATA_DIR is set).",
                _schema(
                    query={**STR, "description": "Search terms"},
                    fulltext={"type": "boolean"},
                    collection=STR,
                    tag=STR,
                    item_type=STR,
                    top_level_only={"type": "boolean"},
                    sort=STR,
                    direction={"type": "string", "enum": ["asc", "desc"]},
                    style=STR,
                    limit={"type": "integer"},
                    start={"type": "integer"},
                ),
                [],
                True,
            ),
            "get_item": (z.get_item, "Full metadata, abstract, citekey, attachments, and notes for one item.", _schema(key=STR, style=STR), ["key"], True),
            "get_by_citekey": (z.get_by_citekey, "Look up a Zotero item by Better BibTeX citekey.", _schema(citekey=STR), ["citekey"], True),
            "get_fulltext": (z.get_fulltext, "Extract paginated attachment full text (PDF preferred).", _schema(key=STR, attachment_key=STR, offset={"type": "integer"}, max_chars={"type": "integer"}), ["key"], True),
            "get_annotations": (z.get_annotations, "List PDF/EPUB highlights, comments, colors, and page labels.", _schema(key=STR), ["key"], True),
            "get_notes": (z.get_notes, "Return child notes of a Zotero item as plain text.", _schema(key=STR), ["key"], True),
            "list_collections": (z.list_collections, "List Zotero collections (with SQLite offline fallback).", _schema(filter=STR), [], True),
            "list_tags": (z.list_tags, "List tags in the Zotero library.", _schema(filter=STR, limit={"type": "integer"}), [], True),
            "format": (
                z.format_items,
                "Format Zotero items as bibliography, citation, BibTeX, BibLaTeX, RIS, or CSL-JSON.",
                _schema(keys=KEYS, format={"type": "string", "enum": ["bibliography", "citation", "bibtex", "biblatex", "ris", "csljson"]}, style=STR, locale=STR),
                ["keys"],
                True,
            ),
            "authorize_writes": (z.authorize_writes, "Request local write key from Zotero.", _schema(force={"type": "boolean"}), [], False),
            "create_note": (z.create_note, "Create a Markdown or HTML Zotero note.", _schema(content=STR, parent_key=STR, collection=STR, tags={"type": "array", "items": STR}), ["content"], False),
            "edit_tags": (z.edit_tags, "Add or remove tags on Zotero items.", _schema(keys=KEYS, add={"type": "array", "items": STR}, remove={"type": "array", "items": STR}), ["keys"], False),
            "set_collection": (z.set_collection, "Add or remove items from a Zotero collection.", _schema(keys=KEYS, collection=STR, remove={"type": "boolean"}), ["keys", "collection"], False),
            "create_collection": (z.create_collection, "Create a Zotero collection.", _schema(name=STR, parent=STR), ["name"], False),
            "create_item": (z.create_item, "Create a bibliographic Zotero item.", _schema(item_type=STR, fields={"type": "object"}, creators={"type": "array", "items": {"type": "object"}}, tags={"type": "array", "items": STR}, collections={"type": "array", "items": STR}), ["item_type", "fields"], False),
            "update_item": (z.update_item, "Update fields on an existing Zotero item.", _schema(key=STR, fields={"type": "object"}), ["key", "fields"], False),
            # --- NotebookLM & Sync Ledger (7) ---
            "get_selected_in_zotero": (lambda _a: n.get_zotero_selection(), "Get live selected items and active collection from Zotero UI endpoint.", _schema(), [], True),
            "compile_notebooklm_packet": (
                lambda a: n.compile_packet(
                    keys=a.get("keys"),
                    collection=a.get("collection"),
                    query=a.get("query"),
                    tag=a.get("tag"),
                    bundle_mode=a.get("bundle_mode") or "merged",
                    max_words_per_bundle=int(a.get("max_words_per_bundle") or 350000),
                    copy_pdfs=bool(a.get("copy_pdfs", True)),
                    stage_dir=a.get("stage_dir"),
                    include_fulltext=bool(a.get("include_fulltext", True)),
                    include_annotations=bool(a.get("include_annotations", True)),
                    include_notes=bool(a.get("include_notes", True)),
                    return_markdown=bool(a.get("return_markdown", False)),
                    packet_name=a.get("packet_name"),
                ),
                "Compile Zotero sources into [p. X | @citekey] page-anchored NotebookLM Markdown bundles.",
                _schema(
                    keys=KEYS,
                    collection=STR,
                    query=STR,
                    tag=STR,
                    bundle_mode={"type": "string", "enum": ["merged", "per_item"]},
                    max_words_per_bundle={"type": "integer"},
                    copy_pdfs={"type": "boolean"},
                    stage_dir=STR,
                    include_fulltext={"type": "boolean"},
                    include_annotations={"type": "boolean"},
                    include_notes={"type": "boolean"},
                    return_markdown={"type": "boolean"},
                    packet_name=STR,
                ),
                [],
                False,
            ),
            "delta_notebooklm_packet": (
                lambda a: n.compute_delta(
                    notebook_url_or_id=a["notebook_url_or_id"],
                    collection=a.get("collection"),
                    keys=a.get("keys"),
                    compile_if_changes=bool(a.get("compile_if_changes", True)),
                    mark_synced=bool(a.get("mark_synced", False)),
                    bundle_mode=a.get("bundle_mode") or "merged",
                    copy_pdfs=bool(a.get("copy_pdfs", True)),
                    stage_dir=a.get("stage_dir"),
                ),
                "Compare Zotero items against the local NotebookLM sync ledger and compile only changed items.",
                _schema(
                    notebook_url_or_id=STR,
                    collection=STR,
                    keys=KEYS,
                    compile_if_changes={"type": "boolean"},
                    mark_synced={"type": "boolean"},
                    bundle_mode={"type": "string", "enum": ["merged", "per_item"]},
                    copy_pdfs={"type": "boolean"},
                    stage_dir=STR,
                ),
                ["notebook_url_or_id"],
                False,
            ),
            "save_notebooklm_synthesis": (
                lambda a: n.save_synthesis_to_zotero(
                    content=a["content"],
                    title=a.get("title"),
                    notebook_url=a.get("notebook_url"),
                    parent_key=a.get("parent_key"),
                    collection=a.get("collection"),
                    auto_link_cited=bool(a.get("auto_link_cited", True)),
                    extra_tags=a.get("extra_tags"),
                ),
                "Save synthesis back to Zotero with clickable zotero://select citation links.",
                _schema(content=STR, title=STR, notebook_url=STR, parent_key=STR, collection=STR, auto_link_cited={"type": "boolean"}, extra_tags={"type": "array", "items": STR}),
                ["content"],
                False,
            ),
            "generate_notebooklm_prompt": (
                lambda a: n.build_prompt(
                    template_id=a.get("template_id") or "synthesis_matrix",
                    keys=a.get("keys"),
                    collection=a.get("collection"),
                    custom_topic=a.get("custom_topic"),
                ),
                "Generate a citekey-grounded research prompt template for NotebookLM.",
                _schema(template_id={"type": "string", "enum": ["synthesis_matrix", "contradictions", "literature_review", "research_gaps", "audio_overview_steering"]}, keys=KEYS, collection=STR, custom_topic=STR),
                [],
                True,
            ),
            "manage_notebooklm_ledger": (
                self._manage_ledger,
                "List or update NotebookLM sync ledger mappings.",
                _schema(action={"type": "string", "enum": ["list", "link", "mark_synced", "item_status"]}, notebook_url=STR, title=STR, collection=STR, keys=KEYS, key=STR),
                ["action"],
                False,
            ),
            "check_notebooklm_inbox": (
                self._check_inbox,
                "Read, add, or resolve items in the Aporia Atelier Task Inbox.",
                _schema(action={"type": "string", "enum": ["list", "add", "resolve"]}, status={"type": "string", "enum": ["pending", "resolved", "all"]}, item_id=STR, resolution_note=STR, title=STR, content=STR, kind=STR, notebook_url=STR, keys=KEYS, collection=STR),
                [],
                False,
            ),
            # --- Obsidian Suite Intelligence (10, strictly read-only & secret-stripped) ---
            "suite_health": (lambda _a: s.inspect_suite_health(), "Report installed/enabled versions for all 9 Aporia Atelier Obsidian plugins (zero secrets).", _schema(), [], True),
            "get_pipeline_cohesion_report": (
                lambda _a: s.get_pipeline_cohesion_report(),
                "Return an end-to-end L0->L5 scholarly pipeline cohesion report (literature notes, 9-slot chromatic distribution, coded segments, memos, audit trail, triage reports, manuscripts, and provenance audits).",
                _schema(),
                [],
                True,
            ),
            "get_taxonomy_palette": (lambda _a: s.read_taxonomy_palette(), "Read active Taxonomy palette slots and colors (whitelisted non-secret keys only).", _schema(), [], True),
            "list_research_objectives": (lambda _a: s.list_research_objectives(), "List saved research objectives and study packs (secret-stripped).", _schema(), [], True),
            "search_coded_segments": (
                lambda a: s.query_coded_segments(code=a.get("code"), query=a.get("query"), limit=int(a.get("limit") or 50)),
                "Search coded qualitative segments (<mark> and ==excerpt== #code/subcode) across the Obsidian vault.",
                _schema(code=STR, query=STR, limit={"type": "integer"}),
                [],
                True,
            ),
            "list_analytical_memos": (
                lambda a: s.list_analytical_memos(code=a.get("code"), query=a.get("query"), limit=int(a.get("limit") or 50)),
                "List standalone YAML analytical memos and inline > [!memo] callouts.",
                _schema(code=STR, query=STR, limit={"type": "integer"}),
                [],
                True,
            ),
            "get_provenance_summary": (lambda _a: s.get_provenance_summary(), "Summarize manuscript and triage report counts and Layer 3.5/4 plugin status.", _schema(), [], True),
            "get_audit_trail": (
                lambda a: s.get_audit_trail(limit=int(a.get("limit") or 100)),
                "Read Lincoln & Guba reflexive codebook evolution entries (qs-ledger-v1) from Qualitative_Audit_Trail.md (IRB-scrubbed).",
                _schema(limit={"type": "integer"}),
                [],
                True,
            ),
            "read_vault_note": (
                lambda a: s.read_vault_note_safe(a["path"], max_chars=int(a.get("max_chars") or 25000)),
                "Safely read a Markdown/text/CSV/base note inside OBSIDIAN_VAULT_PATH (blocks config dirs, traversal, and credential files).",
                _schema(path=STR, max_chars={"type": "integer"}),
                ["path"],
                True,
            ),
            "get_study_chronicle": (
                lambda a: s.get_study_chronicle(
                    study_id=a.get("study_id"),
                    level=a.get("level"),
                    study_path=a.get("study_path"),
                    include_history=bool(a.get("include_history")),
                ),
                "Read the active (or specified) L0->L5 Study Chronicle summary, traffic lights, stage metrics, optional single-level slice, pinnable run history, and vault Chronicle Markdown files (recursively IRB-scrubbed & zero secrets).",
                _schema(
                    study_id=STR,
                    level=STR,
                    study_path=STR,
                    include_history={"type": "boolean"},
                ),
                [],
                True,
            ),
        }

    def _is_mutating_tool_call(self, name: str, args: dict[str, Any], is_readonly: bool) -> bool:
        if is_readonly:
            return False
        if name == "delta_notebooklm_packet":
            return bool(args.get("compile_if_changes", True)) or bool(args.get("mark_synced", False))
        if name == "manage_notebooklm_ledger":
            act = str(args.get("action") or "").strip().lower()
            return act not in {"list", "item_status", "status", "summary"}
        if name == "check_notebooklm_inbox":
            act = str(args.get("action") or "list").strip().lower()
            return act not in {"list", "status", "summary"}
        return True

    def _manage_ledger(self, a: dict[str, Any]) -> Any:
        act = str(a["action"]).strip().lower()
        if act in ("list", "summary"):
            return self.nlm.get_ledger()
        if act in ("item_status", "status"):
            return self.nlm.item_sync_status(a["key"])
        if not self.config.allow_writes:
            raise ZoteroError("Write tools are disabled (APORIA_MCP_ALLOW_WRITES=0).")
        if act in ("link", "mark_synced"):
            return self.nlm.link_notebook(
                notebook_url=a["notebook_url"],
                title=a.get("title"),
                collection=a.get("collection"),
                keys=a.get("keys"),
                mark_synced=(act == "mark_synced") or bool(a.get("mark_synced")),
            )
        raise ZoteroError(f"Unknown ledger action: {act}")

    def _check_inbox(self, a: dict[str, Any]) -> Any:
        act = str(a.get("action") or "list").strip().lower()
        if act in ("list", "status", "summary"):
            return {"items": self.nlm.list_inbox(status=a.get("status") or "pending")}
        if not self.config.allow_writes:
            raise ZoteroError("Write tools are disabled (APORIA_MCP_ALLOW_WRITES=0).")
        if act == "add":
            return self.nlm.add_to_inbox(
                title=a.get("title") or "Research Task",
                content=a.get("content") or "",
                kind=a.get("kind") or "verify_synthesis",
                notebook_url=a.get("notebook_url"),
                keys=a.get("keys"),
                collection=a.get("collection"),
            )
        if act == "resolve":
            return self.nlm.resolve_inbox_item(a["item_id"], a.get("resolution_note"))
        raise ZoteroError(f"Unknown inbox action: {act}")

    def tool_list(self) -> list[dict[str, Any]]:
        out = []
        for name, (_, desc, schema, req, ro) in self.tools.items():
            sch = dict(schema)
            if req:
                sch["required"] = req
            out.append(
                {
                    "name": name,
                    "description": desc,
                    "inputSchema": sch,
                    "annotations": {"readOnlyHint": ro, "destructiveHint": False, "openWorldHint": False},
                }
            )
        return out

    def resources_list(self) -> list[dict[str, str]]:
        return [
            {"uri": "aporia://suite/health", "name": "Suite Health", "mimeType": "application/json"},
            {"uri": "aporia://suite/cohesion", "name": "End-to-End L0-L5 Pipeline Cohesion", "mimeType": "application/json"},
            {"uri": "aporia://suite/chronicle", "name": "Active L0-L5 Study Chronicle", "mimeType": "application/json"},
            {"uri": "aporia://suite/palette", "name": "Taxonomy Palette", "mimeType": "application/json"},
            {"uri": "aporia://suite/objectives", "name": "Research Objectives", "mimeType": "application/json"},
            {"uri": "aporia://suite/audit-trail", "name": "Qualitative Reflexive Audit Trail", "mimeType": "application/json"},
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        self.suite._irb.ensure_valid()
        if uri == "aporia://suite/health":
            payload = self.suite.inspect_suite_health()
        elif uri == "aporia://suite/cohesion":
            payload = self.suite.get_pipeline_cohesion_report()
        elif uri == "aporia://suite/chronicle":
            payload = self.suite.get_study_chronicle()
        elif uri == "aporia://suite/palette":
            payload = self.suite.read_taxonomy_palette()
        elif uri == "aporia://suite/objectives":
            payload = self.suite.list_research_objectives()
        elif uri == "aporia://suite/audit-trail":
            payload = self.suite.get_audit_trail()
        else:
            raise ValueError(f"Unknown resource URI: {uri}")
        payload, _ = self.suite._irb.scrub_value(payload)
        return {"contents": [{"uri": uri, "mimeType": "application/json", "text": json.dumps(payload, ensure_ascii=False, indent=2)}]}

    def prompts_list(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "lit-review-matrix",
                "description": "Compile a citation-grounded literature review matrix preserving [p. X | @citekey] provenance across Zotero and Obsidian.",
                "arguments": [
                    {"name": "topic", "description": "Research topic or construct to synthesize", "required": True},
                    {"name": "collection", "description": "Optional Zotero collection name", "required": False},
                ],
            },
            {
                "name": "rebuttal-evidence-pack",
                "description": "Assemble verbatim vault/Zotero counter-evidence and revised passages for a peer-review Revise & Resubmit (R&R) response.",
                "arguments": [
                    {"name": "reviewer_critique", "description": "Reviewer critique or comment text", "required": True},
                    {"name": "manuscript_path", "description": "Optional relative vault path to the manuscript", "required": False},
                ],
            },
            {
                "name": "viva-defense-grill",
                "description": "Run an adversarial doctoral defense examiner session grounded strictly in coded quotes and methodological gaps.",
                "arguments": [
                    {"name": "topic", "description": "Dissertation chapter or theoretical claim to examine", "required": True},
                    {"name": "depth", "description": "strict | standard", "required": False},
                ],
            },
            {
                "name": "codebook-consistency-audit",
                "description": "Audit qualitative #subcode consistency, analytical memos, and Lincoln & Guba reflexive audit trail entries.",
                "arguments": [
                    {"name": "code_prefix", "description": "Optional hierarchical code prefix (e.g. provenance/custody)", "required": False},
                ],
            },
            {
                "name": "delta-notebooklm-brief",
                "description": "Compile only newly added or modified Zotero items into a [p. X | @citekey] NotebookLM delta packet and grounded prompt.",
                "arguments": [
                    {"name": "notebook_url", "description": "Target NotebookLM notebook URL or identifier", "required": True},
                    {"name": "collection", "description": "Optional Zotero collection name", "required": False},
                ],
            },
            {
                "name": "pre-submission-integrity-check",
                "description": "Verify verbatim quotes, page locators, retraction risks, and codebook audit trails prior to journal or committee submission.",
                "arguments": [
                    {"name": "manuscript_path", "description": "Relative vault path to the draft chapter or paper", "required": True},
                ],
            },
        ]

    def get_prompt(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        contract = (
            "PROVENANCE CONTRACT: Never invent citations, DOIs, quotes, or page numbers. "
            "Every factual claim or direct quote MUST come from Aporia Atelier MCP tool output "
            "and preserve exact [p. X | @citekey] anchors."
        )
        if name == "lit-review-matrix":
            topic = str(args.get("topic") or "target research topic").strip()
            coll = str(args.get("collection") or "").strip()
            scope = f" in Zotero collection {coll!r}" if coll else ""
            text = (
                f"Build a structured literature review synthesis matrix for {topic!r}{scope}.\n"
                f"1. Call `list_research_objectives` and `get_taxonomy_palette` to inspect active lenses.\n"
                f"2. Call `search` (and `get_annotations` / `search_coded_segments`) to gather verbatim findings, methods, and gaps.\n"
                f"3. Present columns: Study (@citekey), Paradigm/Method, Verbatim Key Finding [p. X | @citekey], Contrasting Tension, and Open Gap.\n{contract}"
            )
        elif name == "rebuttal-evidence-pack":
            critique = str(args.get("reviewer_critique") or "").strip()
            ms = str(args.get("manuscript_path") or "").strip()
            ms_step = f" Read {ms!r} via `read_vault_note` first." if ms else ""
            text = (
                f"Prepare a peer-review Revise & Resubmit (R&R) evidence pack addressing:\n\"{critique}\"\n"
                f"1.{ms_step} Call `search`, `get_annotations`, `search_coded_segments`, and `get_audit_trail` for corroborating or reframing evidence.\n"
                f"2. Draft: (a) Diplomatic Author Response, (b) Verbatim Supporting Evidence with [p. X | @citekey], and (c) Proposed Revised Manuscript Passage.\n{contract}"
            )
        elif name == "viva-defense-grill":
            topic = str(args.get("topic") or "core dissertation argument").strip()
            depth = str(args.get("depth") or "strict").strip()
            text = (
                f"Conduct a {depth} doctoral viva examination on {topic!r}.\n"
                f"1. Call `list_research_objectives`, `search_coded_segments`, `list_analytical_memos`, and `search` to locate methodological limits and contrasting authors.\n"
                f"2. Pose 5 probing committee questions targeting epistemological tensions, sample/design limits, and discrepant literature, citing [p. X | @citekey] for every challenge.\n{contract}"
            )
        elif name == "codebook-consistency-audit":
            prefix = str(args.get("code_prefix") or "").strip()
            filt = f" filtered to code prefix {prefix!r}" if prefix else ""
            text = (
                f"Audit qualitative codebook consistency{filt}.\n"
                f"1. Call `search_coded_segments`, `list_analytical_memos`, and `get_audit_trail`.\n"
                f"2. Identify potential code overlap, thin single-instance codes, unmemoed axial categories, and verify dependability trail continuity.\n{contract}"
            )
        elif name == "delta-notebooklm-brief":
            nb = str(args.get("notebook_url") or "active-notebook").strip()
            coll = str(args.get("collection") or "").strip()
            coll_hint = f" for collection {coll!r}" if coll else ""
            text = (
                f"Execute a delta-synced NotebookLM packet build for {nb!r}{coll_hint}.\n"
                f"1. Call `delta_notebooklm_packet` (with `mark_synced=false` until upload completes) and `generate_notebooklm_prompt`.\n"
                f"2. Report exact new/changed item counts, bundle file paths, and the ready-to-paste grounded prompt.\n{contract}"
            )
        elif name == "pre-submission-integrity-check":
            ms = str(args.get("manuscript_path") or "").strip()
            text = (
                f"Run a pre-submission scholarly integrity review on {ms!r}.\n"
                f"1. Call `read_vault_note` on {ms!r}, `get_provenance_summary`, `get_audit_trail`, and spot-check cited sources with `get_by_citekey` and `get_annotations`.\n"
                f"2. Flag missing page locators on direct quotes, unverified claims, single-author concentration, or missing references.\n{contract}"
            )
        else:
            raise ValueError(f"Unknown prompt: {name}")
        return {
            "description": next((p["description"] for p in self.prompts_list() if p["name"] == name), name),
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        }

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        method, rid = req.get("method"), req.get("id")
        if rid is None:
            return None
        try:
            if method == "initialize":
                pv = (req.get("params") or {}).get("protocolVersion") or "2025-06-18"
                result: Any = {
                    "protocolVersion": pv,
                    "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": __version__},
                    "instructions": (
                        "Local-first scholarly research bridge connecting Zotero, NotebookLM packets, "
                        "and Obsidian vaults. Prefer Better BibTeX citekeys (@citekey) and [p. X | @citekey] anchors."
                    ),
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tool_list()}
            elif method == "tools/call":
                params = req.get("params") or {}
                name = params.get("name")
                if name not in self.tools:
                    raise ValueError(f"Unknown tool: {name}")
                fn, _, _, _, is_readonly = self.tools[name]
                call_args = params.get("arguments") or {}
                if self._is_mutating_tool_call(name, call_args, is_readonly) and not self.config.allow_writes:
                    result = {
                        "content": [{"type": "text", "text": "Write tools are disabled (APORIA_MCP_ALLOW_WRITES=0)."}],
                        "isError": True,
                    }
                else:
                    try:
                        # Fail-closed IRB Shield gate & central recursive output scrubbing for ALL 33 tools (B2-W2-FA-08)
                        self.suite._irb.ensure_valid()
                        out = fn(call_args)
                        out, _ = self.suite._irb.scrub_value(out)
                        text = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1)
                        result = {"content": [{"type": "text", "text": text}], "isError": False}
                    except (ZoteroError, KeyError, ValueError) as exc:
                        msg = f"Missing argument: {exc}" if isinstance(exc, KeyError) else str(exc)
                        result = {"content": [{"type": "text", "text": msg}], "isError": True}
            elif method == "resources/list":
                result = {"resources": self.resources_list()}
            elif method == "resources/read":
                uri = (req.get("params") or {}).get("uri") or ""
                result = self.read_resource(uri)
            elif method == "prompts/list":
                result = {"prompts": self.prompts_list()}
            elif method == "prompts/get":
                params = req.get("params") or {}
                result = self.get_prompt(str(params.get("name") or ""), params.get("arguments"))
            else:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not found: {method}"}}
            return {"jsonrpc": "2.0", "id": rid, "result": result}
        except Exception as exc:  # noqa: BLE001
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"{type(exc).__name__}: {exc}"}}

    def run_stdio(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_s = stdin if stdin is not None else sys.stdin
        out_s = stdout if stdout is not None else sys.stdout
        for line in in_s:
            raw = line.strip()
            if not raw:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                out_s.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}) + "\n")
                out_s.flush()
                continue
            items = payload if isinstance(payload, list) else [payload]
            for req in items:
                if not isinstance(req, dict):
                    continue
                resp = self.handle_request(req)
                if resp is not None:
                    out_s.write(json.dumps(resp, ensure_ascii=False) + "\n")
                    out_s.flush()
