---
name: zotero-notebooklm
description: Standalone Zotero 7-10 and Google NotebookLM research workflows (plus optional Obsidian L0-L5 Suite Intelligence) via the aporia-atelier MCP server — literature search, PDF annotation digests, literature-review matrices, APA 7/BibTeX citation formatting, [p. X | @citekey] NotebookLM packet compilation and delta-sync, automated browser upload to notebooklm.google.com, forensic PDF page-level fact-checking of NotebookLM syntheses, and @citekey-linked Zotero note write-back. Use whenever the user mentions Zotero, NotebookLM, their library, a citekey (@author2024), saved papers, PDF highlights/annotations, or academic citations.
---

# Zotero ↔ AI Agent ↔ Google NotebookLM Research Workflows

This skill drives the `aporia-atelier` MCP server (`33` tools, `6` resources, `6` prompts). It works **100% standalone with Zotero Desktop + Google NotebookLM** (zero Obsidian vault required), and automatically unlocks `L0 → L5` Suite Intelligence when `OBSIDIAN_VAULT_PATH` (or Zotero's `/aporia-atelier/suite` loopback endpoint) is active.

## Available MCP Tools (`aporia-atelier`)

- **Zotero Library (`16` tools):** `search` *(with read-only `zotero.sqlite` offline fallback)*, `get_item`, `get_by_citekey`, `get_fulltext`, `get_annotations`, `get_notes`, `list_collections`, `list_tags`, `format`, `authorize_writes`, `create_note`, `edit_tags`, `set_collection`, `create_collection`, `create_item`, `update_item`.
- **Google NotebookLM & Provenance Sync (`7` tools):** `get_selected_in_zotero`, `compile_notebooklm_packet`, `delta_notebooklm_packet`, `save_notebooklm_synthesis`, `generate_notebooklm_prompt`, `manage_notebooklm_ledger`, `check_notebooklm_inbox`.
- **Optional Suite Intelligence (`10` read-only, IRB-scrubbed tools):** `suite_health`, `get_taxonomy_palette`, `list_research_objectives`, `search_coded_segments`, `list_analytical_memos`, `get_provenance_summary`, `read_vault_note`, `get_audit_trail`, `get_pipeline_cohesion_report`, `get_study_chronicle`.

---

## 1. Locating & Reading Papers in Zotero

1. **"This paper" / "my current Zotero selection"** → call `get_selected_in_zotero`.
2. **Citekey given (`@smith2024`)** → call `get_by_citekey`.
3. **Collection named** → call `list_collections` with `filter`, then `search` with `collection=<key>` (paginate with `start` when needed).
4. **Topic search** → call `search` with `query`. If title/creator/abstract hits are sparse, retry with `fulltext=true` to search indexed PDF text and Zotero notes (results lift cleanly to parent items).
5. **Reading high-signal evidence** → call `get_item` (metadata, abstract, attachments, notes), then `get_annotations` (the scholar's own highlights and margin comments are highest signal). Use `get_fulltext` (`<= 60,000` chars per page chunk via `next_offset`) when full-paper context or claim verification is needed.

---

## 2. Three-Way `Zotero ↔ Agent ↔ Google NotebookLM` Provenance Loop

Standard PDF uploads to Google NotebookLM lose `@citekey` identifiers and exact journal page numbers. Always use the page-anchored packet workflow below so every NotebookLM synthesis remains verifiable and citable:

### Step A — Compile `[p. X | @citekey]` Citation-Anchored Source Packets
- Call `compile_notebooklm_packet` with `collection`, `keys`, `query`, `tag`, or omit the filter to compile the active Zotero selection.
- Every compiled Markdown bundle embeds a `=== ZOTERO METADATA BLOCK ===` (`@citekey`, DOI, APA 7th reference) and inline `[p. X | @citekey]` page markers extracted from the PDF text layer and user annotations (`<= 350,000` words per bundle).

### Step B — Automated Browser Upload to `notebooklm.google.com` (Antigravity `browser` Subagent)
When the user asks to upload or sync a Zotero collection/selection directly into Google NotebookLM:
1. Pass `stage_dir="<Artifact Directory Path>/browser_sandbox/uploads"` to `compile_notebooklm_packet` (or `delta_notebooklm_packet`) so single-segment `.md` (and optional `.pdf`) packet files are staged directly into `browser_sandbox/uploads/`.
2. Delegate to the `browser` subagent (`Model: "flash"`) with a clear completion condition: navigate to `https://notebooklm.google.com`, open the target notebook (or create a new titled notebook), click **Add sources → Upload files**, attach the bare staged filename(s), wait for source indexing to finish, and return the notebook URL.
3. Only after upload succeeds, record the sync in the local ledger via `manage_notebooklm_ledger` (`action="link"` or `action="mark_synced"`).

### Step C — Incremental Delta Sync (`delta_notebooklm_packet`)
- When a Zotero collection grows or papers gain new PDF highlights, call `delta_notebooklm_packet` with `notebook_url_or_id` and `collection` to compile **only** newly added or re-annotated items since the last ledger fingerprint.

### Step D — Citekey-Grounded Prompting & Forensic PDF Claim Verification
1. **Generate Grounded Prompts:** Call `generate_notebooklm_prompt` (`synthesis_matrix`, `contradictions`, `literature_review`, `research_gaps`, or `audio_overview_steering`) so NotebookLM cites every claim strictly as `[@citekey, p. X]`.
2. **Process & Fact-Check the NotebookLM Inbox (`check_notebooklm_inbox`):**
   - Users running the companion **Aporia NotebookLM Browser Extension** (`browser-extension/`) on `notebooklm.google.com` can queue syntheses into the local inbox (`kind="verify_synthesis"`).
   - Call `check_notebooklm_inbox(action="list")`. For each pending synthesis, extract every `@citekey` and `[p. X]` claim, fetch `get_annotations` / `get_fulltext` for those Zotero items, and verify whether the cited PDF page actually supports the claim.
   - Report verified claims vs. page/attribution discrepancies clearly to the user.
3. **Write Verified Synthesis Back to Zotero (`save_notebooklm_synthesis`):**
   - Call `save_notebooklm_synthesis` to save the verified synthesis into Zotero: it automatically converts `@citekey` tokens into clickable `zotero://select/library/items/<KEY>` deep links, appends a formatted APA 7th reference list, links related items, and applies `notebooklm` + `ai-synthesis` tags.
   - Resolve the processed inbox entry via `check_notebooklm_inbox(action="resolve", item_id=...)`.

---

## 3. Literature Review Matrices, Citations & Zotero Note Templates

- **Literature Matrix:** Build a Markdown table (`Citekey | Year | Design | Sample | Constructs / Measures | Key Findings (p. X) | Limitations`) grounded exclusively in `get_item`, `get_annotations`, and `get_fulltext` results. Mark unreported cells `"n/r"`.
- **Formatted Citations:** Call `format` with `format="citation"` (in-text), `format="bibliography"` (reference list, default `style="apa"` for APA 7th), or `format="bibtex"` / `"biblatex"`.
- **Structured Summary Note Write-Back (`create_note`):** State the target `parent_key` and tags first, then write a concise note containing **Research question**, **Method / sample**, **Key findings (`p. X`)**, **Limitations**, and **Relevance**.
