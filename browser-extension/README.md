# Aporia NotebookLM ↔ Zotero Browser Extension (`Manifest V3`)

Companion zero-dependency WebExtension for **Firefox (`109+`)** and **Chrome / Brave / Edge / Chromium** connecting `https://notebooklm.google.com` directly to your local **Aporia Atelier MCP** loopback HTTP bridge (`127.0.0.1:23120`).

## What It Does on `notebooklm.google.com`

1. **Verify in Inbox (`POST /api/inbox`):** Queues your highlighted (or latest) NotebookLM synthesis + notebook URL into the local MCP inbox (`kind: "verify_synthesis"`) so Antigravity, Claude Desktop, Cursor, or VS Code can forensically fact-check every `@citekey` and `[p. X]` claim against your actual Zotero PDF text layer.
2. **Save to Zotero (`POST /api/save-synthesis`):** Converts `@citekey` citations into clickable `zotero://select/library/items/<KEY>` deep links, appends a formatted APA 7th reference list, and saves the synthesis directly as a tagged Zotero Note.
3. **Copy Citekey Prompt (`POST /api/prompt`) & Check Delta (`POST /api/delta`):** Generates `[p. X | @citekey]`-enforcing prompts (`Synthesis Matrix`, `Contradictions`, `Literature Review`, `Research Gaps`, `Audio Overview Steering`) and checks whether new or re-annotated Zotero papers need delta-syncing into the active notebook.

## Setup (`60 Seconds`)

1. Start the local loopback HTTP bridge with a bearer token:
   ```bash
   APORIA_HTTP_TOKEN="your-local-random-token" aporia-atelier-mcp --http
   ```
2. Load the extension:
   - **Chrome / Edge / Brave / Chromium:** Open `chrome://extensions` → enable **Developer mode** → click **Load unpacked** → select this `browser-extension/` folder.
   - **Firefox / Firefox Nightly:** Open `about:debugging#/runtime/this-firefox` → click **Load Temporary Add-on…** → select `browser-extension/manifest.json` (or build `dist/aporia-notebooklm-bridge.zip` via `python3 scripts/build_webextension.py`).
3. Click the **Aporia Bridge** toolbar icon, paste your `APORIA_HTTP_TOKEN`, and click **Save & Test Bridge**.
