"""CLI entrypoint for aporia-atelier-mcp (stdio MCP default, opt-in --http, --doctor, --init)."""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

from . import SERVER_NAME, __version__
from .config import AporiaConfig
from .http_bridge import create_http_server
from .mcp_server import AporiaMCPServer
from .zotero_client import ZoteroError


def discover_obsidian_vaults(home: Path | None = None) -> list[dict[str, Any]]:
    """Auto-discover local Obsidian vaults from obsidian.json across Linux/macOS/Windows."""
    base = home or Path.home()
    candidates = [
        base / ".config" / "obsidian" / "obsidian.json",
        base / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian" / "obsidian.json",
        base / "snap" / "obsidian" / "current" / ".config" / "obsidian" / "obsidian.json",
        base / "Library" / "Application Support" / "obsidian" / "obsidian.json",
        base / "AppData" / "Roaming" / "obsidian" / "obsidian.json",
    ]
    seen: set[str] = set()
    vaults: list[dict[str, Any]] = []
    for cfg_file in candidates:
        if not cfg_file.is_file():
            continue
        try:
            raw = json.loads(cfg_file.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError):
            continue
        vmap = raw.get("vaults") if isinstance(raw, dict) else None
        if not isinstance(vmap, dict):
            continue
        for vid, meta in vmap.items():
            if not isinstance(meta, dict) or not meta.get("path"):
                continue
            vp = str(Path(str(meta["path"])).expanduser())
            if vp in seen or not Path(vp).is_dir():
                continue
            seen.add(vp)
            vaults.append({"id": str(vid), "name": Path(vp).name, "path": vp, "open": bool(meta.get("open"))})
    return vaults


def discover_zotero_data_dir(home: Path | None = None) -> str | None:
    """Detect common Zotero data directory containing zotero.sqlite."""
    base = home or Path.home()
    for cand in (base / "Zotero", base / "Documents" / "Zotero"):
        if (cand / "zotero.sqlite").is_file():
            return str(cand)
    return None


def build_init_plan(
    *,
    mode: str = "hybrid",
    client: str = "antigravity",
    vault_path: str | None = None,
    zotero_data_dir: str | None = None,
    home: Path | None = None,
    probe_zotero: bool = True,
) -> dict[str, Any]:
    """Build a ready-to-use MCP client configuration snippet with zero hardcoded user paths."""
    vaults = discover_obsidian_vaults(home)
    chosen_vault = vault_path
    if mode == "hybrid" and not chosen_vault and vaults:
        open_v = next((v for v in vaults if v.get("open")), vaults[0])
        chosen_vault = open_v["path"]
    elif mode == "zotero-only":
        chosen_vault = None

    z_dir = zotero_data_dir or discover_zotero_data_dir(home)
    zotero_reachable = False
    if probe_zotero:
        try:
            cfg = AporiaConfig.from_env({})
            mcp = AporiaMCPServer(cfg)
            mcp.zotero.api_get("items", {"limit": 1})
            zotero_reachable = True
        except Exception:  # noqa: BLE001
            zotero_reachable = False

    env_block: dict[str, str] = {"ZOTERO_BASE_URL": "http://127.0.0.1:23119"}
    if z_dir:
        env_block["ZOTERO_DATA_DIR"] = z_dir
    if chosen_vault:
        env_block["OBSIDIAN_VAULT_PATH"] = chosen_vault

    server_entry = {"command": "aporia-atelier-mcp", "args": [], "env": env_block}
    if client == "vscode":
        config_snippet: dict[str, Any] = {"servers": {"aporia-atelier": server_entry}}
    else:
        config_snippet = {"mcpServers": {"aporia-atelier": server_entry}}

    return {
        "server": SERVER_NAME,
        "version": __version__,
        "mode": mode,
        "client": client,
        "zotero_reachable": zotero_reachable,
        "detected_vault_count": len(vaults),
        "detected_zotero_data_dir": bool(z_dir),
        "config": config_snippet,
        "next_steps": [
            "Ensure Zotero Desktop has Settings -> Advanced -> Allow other applications on this computer to communicate with Zotero enabled.",
            "Install CLI once with `pip install .` (or `uv tool install .`) so `aporia-atelier-mcp` is on PATH.",
            f"Paste the `config` JSON into your {client} MCP configuration file.",
        ],
    }


def _doctor(config: AporiaConfig) -> dict[str, object]:
    mcp = AporiaMCPServer(config)
    zotero_reachable = False
    zotero_error: str | None = None
    try:
        mcp.zotero.api_get("items", {"limit": 1})
        zotero_reachable = True
    except ZoteroError as err:
        zotero_error = str(err)
    return {
        "server": SERVER_NAME,
        "version": __version__,
        "python": sys.version.split()[0],
        "config": config.safe_summary(),
        "zotero_reachable": zotero_reachable,
        "zotero_error": zotero_error,
        "suite": mcp.suite.inspect_suite_health(),
        "tool_count": len(mcp.tools),
        "prompt_count": len(mcp.prompts_list()),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=SERVER_NAME, description="Local-first Zotero, NotebookLM & Obsidian MCP server.")
    parser.add_argument("--http", action="store_true", help="Run opt-in loopback HTTP bridge instead of stdio MCP.")
    parser.add_argument("--host", default=None, help="Override APORIA_MCP_HOST (loopback enforced by default).")
    parser.add_argument("--port", type=int, default=None, help="Override APORIA_MCP_PORT.")
    parser.add_argument("--doctor", action="store_true", help="Print safe JSON diagnostic report and exit.")
    parser.add_argument("--init", action="store_true", help="Run auto-discovery setup wizard and print ready-to-use MCP client config JSON.")
    parser.add_argument("--mode", choices=["hybrid", "zotero-only"], default="hybrid", help="Mode for --init (default: hybrid).")
    parser.add_argument("--client", choices=["antigravity", "claude", "cursor", "vscode"], default="antigravity", help="Target MCP host for --init.")
    parser.add_argument("--vault", default=None, help="Explicit Obsidian vault path override for --init.")
    parser.add_argument("--dry-run", action="store_true", help="Preview --init output without writing files (default behavior).")
    parser.add_argument("--version", action="store_true", help="Print version and exit.")
    args = parser.parse_args(argv)

    if args.version:
        print(f"{SERVER_NAME} {__version__}")
        return 0

    if args.init:
        plan = build_init_plan(
            mode=args.mode,
            client=args.client,
            vault_path=args.vault,
            probe_zotero=not args.dry_run,
        )
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0

    cfg = AporiaConfig.from_env()
    if args.host is not None or args.port is not None:
        cfg = dataclasses.replace(
            cfg,
            mcp_host=args.host if args.host is not None else cfg.mcp_host,
            mcp_port=args.port if args.port is not None else cfg.mcp_port,
        )

    if args.doctor:
        print(json.dumps(_doctor(cfg), ensure_ascii=False, indent=2))
        return 0

    mcp = AporiaMCPServer(cfg)
    if args.http:
        httpd = create_http_server(cfg, mcp)

        def _stop(_sig: int, _frame: object) -> None:
            httpd.server_close()
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        sys.stderr.write(f"[{SERVER_NAME}] HTTP bridge listening on http://{cfg.mcp_host}:{httpd.server_port}\n")
        httpd.serve_forever()
        return 0

    mcp.run_stdio()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
