# Contributing to Aporia Atelier MCP

Thank you for contributing to **Aporia Atelier MCP** (Layer 5 · Local-First Model Context Protocol Server of the **Aporia Atelier** Scholarly Research Suite).

## Reporting Bugs & Feature Suggestions

- Run `aporia-atelier-mcp --doctor` to generate a secret-scrubbed JSON diagnostic summary (Python version, loopback health, read-only SQLite fallback, and tool inventory — zero API keys or vault prose).
- If reporting from Obsidian or Zotero alongside MCP, press **`F4`** (**Organon Suite Doctor**), pick **CLI & MCP → Aporia Atelier MCP** in the `SCOPE:` Component Picker, and optionally attach redacted **Capture Cart 2.0** screenshots (`⚠️ Unredacted` guard + batch `✨ Smart Black-out`) to pre-fill a PII-scrubbed GitHub report.

## Local Development & Verification

```bash
git clone https://github.com/Asstrole/aporia-atelier-mcp.git
cd aporia-atelier-mcp
python3 -m compileall -q src tests
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 scripts/pii_gate.py
```

## Architecture & Quality Guidelines

- Keep the runtime 100% Python 3.10+ standard library (zero third-party runtime dependencies).
- Enforce loopback-only HTTP binding by default, fail-closed `APORIA_HTTP_TOKEN` enforcement on all HTTP write endpoints, `Host`/Origin DNS-rebinding guards, `resolve_within_root` symlink confinement, and universal recursive IRB + secret scrubbing (`_scrub_output`) across all tools and resources.
- Use synthetic zero-PII fixtures only in `tests/`.
- **Shared Module Byte-Parity (`cmp -s`):** Shared pure-JS cores and cross-app `pipeline-guide-*` modules across the 18-repository Aporia Atelier suite must remain byte-identical across every consuming repository and pass all unit tests + Zero-PII checks before opening a pull request.

## Pull Requests

1. Fork the repository and create a focused branch from `main`.
2. Add or update unit tests using synthetic, zero-PII fixtures for any behavioral change.
3. Verify all build, test, and privacy checks above pass with zero errors before submitting your pull request.
