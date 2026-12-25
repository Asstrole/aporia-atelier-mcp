"""Tests for config parsing, loopback lock, path confinement, and read-only guards."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from aporia_atelier_mcp.config import (
    AporiaConfig,
    is_blocked_vault_path,
    is_loopback_host,
    resolve_within_root,
    validate_bind_host,
)
from aporia_atelier_mcp.zotero_client import ZoteroClient, ZoteroError


class ConfigAndSecurityTests(unittest.TestCase):
    def test_from_env_parses_values_and_defaults(self) -> None:
        cfg = AporiaConfig.from_env(
            {
                "XDG_DATA_HOME": "/mock/data",
                "XDG_CONFIG_HOME": "/mock/cfg",
                "ZOTERO_BASE_URL": "http://127.0.0.1:23119/",
                "ZOTERO_LIBRARY": "/groups/42/",
                "ZOTERO_DATA_DIR": "/mock/zotero",
                "ZOTERO_LOCAL_API_KEY": "secret-zot-key",
                "ZOTERO_TIMEOUT": "999",
                "OBSIDIAN_VAULT_PATH": "/mock/vault",
                "OBSIDIAN_CONFIG_DIR": ".obsidian-alt",
                "APORIA_MCP_HOST": "127.0.0.1",
                "APORIA_MCP_PORT": "23125",
                "APORIA_ALLOW_NON_LOOPBACK": "no",
                "APORIA_HTTP_TOKEN": "bearer-xyz",
                "APORIA_CORS_ORIGIN": "http://127.0.0.1:3000",
                "APORIA_MCP_ALLOW_WRITES": "0",
            }
        )
        self.assertEqual(cfg.zotero_base_url, "http://127.0.0.1:23119")
        self.assertEqual(cfg.zotero_library, "groups/42")
        self.assertEqual(cfg.zotero_data_dir, Path("/mock/zotero"))
        self.assertEqual(cfg.zotero_timeout, 300.0)
        self.assertEqual(cfg.obsidian_vault_path, Path("/mock/vault"))
        self.assertEqual(cfg.obsidian_config_dir, ".obsidian-alt")
        self.assertEqual(cfg.mcp_port, 23125)
        self.assertFalse(cfg.allow_non_loopback)
        self.assertFalse(cfg.allow_writes)
        self.assertEqual(cfg.data_dir, Path("/mock/data/aporia-atelier-mcp"))
        self.assertEqual(cfg.config_dir, Path("/mock/cfg/aporia-atelier-mcp"))

        summary = cfg.safe_summary()
        self.assertTrue(summary["zotero_local_api_key_set"])
        self.assertTrue(summary["http_token_set"])
        self.assertNotIn("secret-zot-key", repr(summary))
        self.assertNotIn("bearer-xyz", repr(summary))

    def test_from_env_invalid_numbers_fall_back(self) -> None:
        cfg = AporiaConfig.from_env({"ZOTERO_TIMEOUT": "bad", "APORIA_MCP_PORT": "bad", "XDG_DATA_HOME": "/mock/d", "XDG_CONFIG_HOME": "/mock/c"})
        self.assertEqual(cfg.zotero_timeout, 30.0)
        self.assertEqual(cfg.mcp_port, 23120)
        self.assertTrue(cfg.allow_writes)

    def test_loopback_enforcement(self) -> None:
        for ok in ("127.0.0.1", "localhost", "::1", "[::1]", "127.0.0.2"):
            self.assertTrue(is_loopback_host(ok), ok)
            self.assertEqual(validate_bind_host(ok), ok)

        for bad in ("0.0.0.0", "192.168.1.50", "10.0.0.1", "::", "example.org"):
            self.assertFalse(is_loopback_host(bad), bad)
            with self.assertRaises(ValueError):
                validate_bind_host(bad, allow_non_loopback=False)
            self.assertEqual(validate_bind_host(bad, allow_non_loopback=True), bad)

    def test_resolve_within_root_rejects_traversal_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as outside:
            root = Path(tmp)
            note = root / "Notes" / "a.md"
            note.parent.mkdir()
            note.write_text("ok", encoding="utf-8")
            ext = Path(outside) / "secret.md"
            ext.write_text("nope", encoding="utf-8")
            link = root / "escape.md"
            os.symlink(ext, link)

            self.assertEqual(resolve_within_root(root, "Notes/a.md"), note.resolve())

            for bad in ("", "   ", "../etc/passwd", "Notes/../../x.md", "/etc/passwd", "C:/Windows/win.ini", "Notes/a\x00.md", "escape.md"):
                with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                    resolve_within_root(root, bad)

    def test_is_blocked_vault_path(self) -> None:
        blocked = [
            "",
            ".obsidian/plugins/taxonomy-pdf-triage/data.json",
            ".obsidian-custom/app.json",
            ".git/config",
            ".trash/old.md",
            "Private/.env",
            "Private/.env.local",
            "Admin/Developer Credentials.md",
            "secrets.json",
            "local_api_key",
            "04_Private_Doctoral_Accounts_Local_Only/note.md",
        ]
        for rel in blocked:
            self.assertTrue(is_blocked_vault_path(rel, config_dir=".obsidian-custom"), rel)

        allowed = [
            "Notes/paper.md",
            "Research/findings.txt",
            "Tables/matrix.csv",
            "Views/index.base",
        ]
        for rel in allowed:
            self.assertFalse(is_blocked_vault_path(rel, config_dir=".obsidian-custom"), rel)

    def test_allow_writes_false_blocks_zotero_writes(self) -> None:
        cfg = AporiaConfig.from_env(
            {
                "XDG_DATA_HOME": "/mock/d",
                "XDG_CONFIG_HOME": "/mock/c",
                "APORIA_MCP_ALLOW_WRITES": "0",
            }
        )
        client = ZoteroClient(cfg)
        calls = [
            lambda: client.authorize(),
            lambda: client.authorize_writes({}),
            lambda: client.create_note({"content": "hi"}),
            lambda: client.edit_tags({"keys": ["ABCD1234"], "add": ["x"]}),
            lambda: client.set_collection({"keys": ["ABCD1234"], "collection": "COL12345"}),
            lambda: client.create_collection({"name": "New"}),
            lambda: client.create_item({"item_type": "book", "fields": {"title": "T"}}),
            lambda: client.update_item({"key": "ABCD1234", "fields": {"title": "T2"}}),
        ]
        for fn in calls:
            with self.assertRaises(ZoteroError):
                fn()

    def test_stage_dir_confinement_rejects_traversal_and_absolute(self) -> None:
        from aporia_atelier_mcp.notebooklm_core import NotebookLMService

        with tempfile.TemporaryDirectory() as td:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": td,
                    "XDG_CONFIG_HOME": td,
                    "APORIA_MCP_ALLOW_WRITES": "1",
                }
            )
            client = ZoteroClient(cfg)
            mgr = NotebookLMService(client, cfg)
            mgr.resolve_target_keys = lambda **kw: ["ABCD1234"]  # type: ignore[method-assign]
            mgr.compile_item = lambda key, **kw: {  # type: ignore[method-assign]
                "key": key,
                "citekey": "kozak2024",
                "title": "Test",
                "markdown": "[p. 1 | @kozak2024] Hello",
                "word_count": 4,
                "fingerprint": "abc",
                "pdf_paths": [],
            }
            for bad_stage in ("/tmp/escape_dir", "../escape_dir", "sub/../../escape"):
                with self.assertRaises(ValueError, msg=bad_stage):
                    mgr.compile_packet(keys=["ABCD1234"], stage_dir=bad_stage)
            ok = mgr.compile_packet(keys=["ABCD1234"], stage_dir="custom_subdir")
            self.assertTrue(Path(ok["output_dir"]).resolve().is_relative_to(cfg.packets_dir.resolve()))


if __name__ == "__main__":
    unittest.main()
