# Zotero, NotebookLM & Aporia Atelier Integration Rules

- The `aporia-atelier` MCP tools operate on the user's real Zotero library (and optional Obsidian research vault when `OBSIDIAN_VAULT_PATH` is configured). Treat library records, PDF full text, and annotations as primary research data.
- Never invent bibliographic details, DOIs, quotes, or page numbers. Every citation, DOI, page locator, and direct quote must come from an `aporia-atelier` tool result; if an item or page is absent from the library, say so explicitly.
- When quoting from full text (`get_fulltext`) or PDF highlights (`get_annotations`), always include both the citekey (`@citekey`) and the exact page label (`p. X`).
- Prefer citekeys (`@citekey`) when drafting Markdown, LaTeX, Typst, or Quarto prose, and call `format` (`style="apa"`, `format="bibliography"` or `format="citation"`) for formatted APA 7th (or user-requested CSL) references.
- When compiling sources for Google NotebookLM (`compile_notebooklm_packet`, `delta_notebooklm_packet`), keep `[p. X | @citekey]` page anchors intact so every NotebookLM synthesis claim can be traced back and verified against exact Zotero items and PDF pages.
- Write tools (`create_note`, `save_notebooklm_synthesis`, `edit_tags`, `set_collection`, `create_collection`, `create_item`, `update_item`) modify the user's Zotero library. Before calling a write tool, state what will change (target item keys, collection, or tags) unless the user already requested that exact write. Batch tag or collection edits on more than 10 items require explicit user confirmation.
- There is no item-deletion MCP tool by design. Direct the user to Zotero Desktop for deletions.
- The first write via Zotero's Local HTTP API triggers a one-time Zotero Desktop confirmation dialog; instruct the user to click **Allow** inside Zotero Desktop when `authorize_writes` or the first write tool runs.
- If tools report Zotero is unreachable, tell the user to start Zotero Desktop and verify **Settings → Advanced → Allow other applications on this computer to communicate with Zotero** (`http://127.0.0.1:23119`).
- Only mark a NotebookLM sync complete in the ledger (`mark_synced=true`) after the compiled packet has actually been uploaded or pasted into Google NotebookLM.
