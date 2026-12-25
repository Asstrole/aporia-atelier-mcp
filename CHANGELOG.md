# Changelog

## [1.2.0] - 2026-12-25

- **Public Beta HTTP Bridge & IRB Shield Hardening (`2026-12-25` Public Beta):** Hardened `http_bridge.py` (`30s` socket timeout, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, strict `Transfer-Encoding` & negative `Content-Length` rejection), expanded `suite_intel.py` `VaultIRBScrubber` to accept `entries`/`participants`/`pseudonyms`/`mappings` with pre-fold `__proto__`/`constructor`/`prototype` key guards, and wrapped `mcp_server.py` `read_resource` behind central fail-closed `_irb.ensure_valid()` + `scrub_value()` enforcement.
- **Wave 2 IRB Shield, HTTP Auth & Indexing Hardening (`Battery 02`):** Closed CJK/unspaced-script and prefix-shadowing IRB bypasses in `VaultIRBScrubber`, enforced central fail-closed recursive IRB scrubbing across all `33` MCP tools (including all Zotero read tools) and HTTP bridge responses, blocked raw PDF copying (`pdfs_blocked_by_irb_shield: true`) and eliminated pre-scrub search-oracle inference in `query_coded_segments` / `list_analytical_memos`, restricted HTTP bridge CORS origins and required `APORIA_HTTP_TOKEN` for HTTP write routes, added Unicode `#code` extraction, UTF-8 BOM frontmatter & $O(N)$ `<mark>` line indexing, post-filter Zotero loopback gating, cache pruning, `.md`/2 MiB `study_path` caps, Pass-1 line claiming (`l0`/`l1`/`l15` breakdown), and read-only IRB-scrubbed `.qdc` codebook inspection in `get_pipeline_cohesion_report`.
- **Pre-Launch Tool #33 `get_study_chronicle`, Universal Recursive Scrubber & Bridge Hardening (`Battery 01`):** Added Tool #33 `get_study_chronicle` (`level`, `study_path`, `include_history`, `traffic_lights` + fallback chain) & Resource #6 `aporia://suite/chronicle` (`33` tools · `6` resources · `6` prompts), enforced universal recursive `_scrub_output` across all tools & resources plus `notebooklm_core.py` IRB pseudonymization, hardened HTTP bridge CSRF/DNS-rebinding/`allow_writes` checks & allowlist HTML sanitization, validated Zotero item keys (`_validate_zotero_key`), and uncapped `slot_distribution`.

### Added
- **Zero-Dependency `--init` Auto-Discovery Wizard:** Auto-discovers Zotero data folders and Obsidian vaults (`--mode hybrid|zotero-only`, `--client antigravity|claude|cursor|vscode`, `--dry-run`) with automatic config backups.
- **6 Native MCP Scholarly Prompts (`prompts/list` & `prompts/get`):** `lit-review-matrix`, `rebuttal-evidence-pack`, `viva-defense-grill`, `codebook-consistency-audit`, `delta-notebooklm-brief`, and `pre-submission-integrity-check`.
- **Tool #31 (`get_audit_trail`), Resource #4 (`aporia://suite/audit-trail`) & Automatic IRB Shield:** Exposes Lincoln & Guba `qs-ledger-v1` codebook transitions while hard-blocking `_IRB_Key_Local_Only/pseudonyms.json` and scrubbing real participant identifiers when armed.
- **Performance & Branding Polish:** Pre-compiled all 17 regexes in `suite_intel.py` with `(mtime_ns, size)` per-file & IRB scrubber caches, pushed SQLite `HAVING`/`LIMIT`/`OFFSET` filtering into `_sqlite_search()`, eliminated `2×` `pdftotext` compilation in `compute_delta()`, skipped redundant offline loopback probes, and unified GitHub masthead + social-preview branding.
- **Full 9-Slot Coded-Segment Format Parity & Tool #32 `get_pipeline_cohesion_report` (`suite_intel.py`, `mcp_server.py`):** Expanded `query_coded_segments` across multi-line `<mark>`/`<u>` spans, `data-tnt-subcode` + `slot-1..9` co-retention, `[!tnt-1..9]` callouts, and `.tzs-dot` highlights, and added `get_pipeline_cohesion_report` (`32` tools) plus resource `aporia://suite/cohesion` (`5` resources).


## [1.1.0] - 2026-12-21

- **Vault-Free & Hybrid Zotero Desktop Loopback Suite Intelligence (`/aporia-atelier/suite`):** `inspect_suite_health`, `read_taxonomy_palette`, `list_research_objectives`, and `query_coded_segments` now query Zotero Desktop's loopback endpoint via a proxy-immune `127.0.0.1`/`localhost` opener with recursive `_strip_secrets` scrubbing—giving Zotero-only researchers full MCP suite intelligence even without an Obsidian vault.

## 1.0.0 — 2026-12-21
- Initial public-ready release of **Aporia Atelier MCP** (pure Python 3.10+ stdlib, zero external dependencies).
- Env-configured Zotero client (HTTP Local API v3 + Better BibTeX + read-only `zotero.sqlite` offline fallback).
- NotebookLM citation-anchored (`[p. X | @citekey]`) packet compiler, delta ledger, citekey linker, prompt templates, and task inbox.
- Read-only Obsidian Suite Intelligence tools (7 tools + 3 MCP resources) with recursive secret stripping and path-confined note reads.
- Loopback-locked HTTP bridge with scoped CORS and optional `hmac.compare_digest` bearer token auth.
- 5 generic client config templates, GitHub Actions CI workflow (Python 3.10/3.12/3.13), and Zero-PII gate.
