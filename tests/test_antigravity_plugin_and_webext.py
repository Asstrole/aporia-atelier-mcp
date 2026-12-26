"""Tests for turnkey Antigravity plugin bundle, NotebookLM WebExtension, and token-gated extension CORS."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from aporia_atelier_mcp.__main__ import install_antigravity_plugin
from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.http_bridge import create_http_server

REPO_ROOT = Path(__file__).resolve().parent.parent


class AntigravityPluginAndWebExtensionTests(unittest.TestCase):
    def test_antigravity_plugin_manifest_skill_and_rules_valid(self) -> None:
        plugin_json = json.loads((REPO_ROOT / "plugin.json").read_text(encoding="utf-8"))
        allowed_keys = {
            "name",
            "description",
            "logo",
            "suggestedPrompts",
            "displayName",
            "version",
            "author",
            "homepage",
            "repository",
            "disabled",
        }
        self.assertTrue(set(plugin_json.keys()).issubset(allowed_keys))
        self.assertEqual(plugin_json["name"], "aporia-atelier-mcp")
        self.assertEqual(len(plugin_json["suggestedPrompts"]), 3)

        logo_fp = REPO_ROOT / plugin_json["logo"]
        self.assertTrue(logo_fp.is_file())
        ET.parse(logo_fp)

        mcp_cfg = json.loads((REPO_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("aporia-atelier", mcp_cfg["mcpServers"])

        skill_md = (REPO_ROOT / "skills" / "zotero-notebooklm" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: zotero-notebooklm", skill_md)
        self.assertIn("compile_notebooklm_packet", skill_md)
        self.assertIn("check_notebooklm_inbox", skill_md)

        rules_md = (REPO_ROOT / "rules" / "AGENTS.md").read_text(encoding="utf-8")
        self.assertFalse(rules_md.lstrip().startswith("---"), "Plugin rules/AGENTS.md must not contain YAML frontmatter")
        self.assertIn("[p. X | @citekey]", rules_md)

    def test_install_antigravity_plugin_dry_run_and_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            (fake_home / "Zotero").mkdir(parents=True)
            (fake_home / "Zotero" / "zotero.sqlite").write_bytes(b"")
            target = Path(tmp) / "installed-plugin"

            dry = install_antigravity_plugin(
                mode="zotero-only",
                plugin_dir=target,
                home=fake_home,
                dry_run=True,
            )
            self.assertFalse(dry["installed"])
            self.assertFalse(target.exists())

            done = install_antigravity_plugin(
                mode="zotero-only",
                plugin_dir=target,
                home=fake_home,
                dry_run=False,
            )
            self.assertTrue(done["installed"])
            self.assertTrue((target / "plugin.json").is_file())
            self.assertTrue((target / "assets" / "logo.svg").is_file())
            self.assertTrue((target / "skills" / "zotero-notebooklm" / "SKILL.md").is_file())
            self.assertTrue((target / "rules" / "AGENTS.md").is_file())
            written_mcp = json.loads((target / "mcp_config.json").read_text(encoding="utf-8"))
            env = written_mcp["mcpServers"]["aporia-atelier"]["env"]
            self.assertEqual(env["ZOTERO_DATA_DIR"], str(fake_home / "Zotero"))
            self.assertNotIn("OBSIDIAN_VAULT_PATH", env)

    def test_webextension_manifest_hygiene_and_deterministic_zip(self) -> None:
        ext_dir = REPO_ROOT / "browser-extension"
        manifest = json.loads((ext_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["manifest_version"], 3)
        self.assertEqual(manifest["content_scripts"][0]["matches"], ["https://notebooklm.google.com/*"])
        self.assertEqual(
            manifest["browser_specific_settings"]["gecko"]["id"],
            "{d74a0e12-8b91-4c7a-9e54-2f10a9e4c120}",
        )
        ET.parse(ext_dir / "icons" / "icon.svg")

        for js_name in ("background.js", "content.js", "popup.js"):
            src = (ext_dir / js_name).read_text(encoding="utf-8")
            self.assertNotIn("innerHTML", src)
            self.assertNotIn("eval(", src)
        for css_name in ("content.css", "popup.css"):
            css = (ext_dir / css_name).read_text(encoding="utf-8")
            self.assertNotIn("!important", css)

        import importlib.util

        spec = importlib.util.spec_from_file_location("build_webextension", REPO_ROOT / "scripts" / "build_webextension.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as tmp_out:
            zpath = mod.build_zip(Path(tmp_out))
            self.assertTrue(zpath.is_file())
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("manifest.json", names)
            self.assertIn("background.js", names)
            self.assertIn("content.js", names)
            self.assertIn("popup.html", names)

    def test_http_bridge_extension_origin_requires_valid_bearer_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "APORIA_MCP_HOST": "127.0.0.1",
                    "APORIA_MCP_PORT": "0",
                    "APORIA_MCP_ALLOW_WRITES": "1",
                    "APORIA_HTTP_TOKEN": "secret-local-bridge-token",
                }
            )
            httpd = create_http_server(cfg)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            port = httpd.server_port
            moz_origin = "moz-extension://12345678-abcd-4321-9999-abcdef012345"
            chrome_origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
            try:
                # 1. Extension Origin WITHOUT valid token is rejected with 403
                c1 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    c1.request("GET", "/api/status", headers={"Host": f"127.0.0.1:{port}", "Origin": moz_origin})
                    r1 = c1.getresponse()
                    r1.read()
                    self.assertEqual(r1.status, 403)
                finally:
                    c1.close()

                # 2. Web page Origin EVEN WITH token is rejected with 403
                c2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    c2.request(
                        "GET",
                        "/api/status",
                        headers={
                            "Host": f"127.0.0.1:{port}",
                            "Origin": "https://notebooklm.google.com",
                            "Authorization": "Bearer secret-local-bridge-token",
                        },
                    )
                    r2 = c2.getresponse()
                    r2.read()
                    self.assertEqual(r2.status, 403)
                finally:
                    c2.close()

                # 3. OPTIONS preflight + authenticated POST /api/inbox from Firefox & Chromium extensions succeed
                for ext_origin in (moz_origin, chrome_origin):
                    c_opt = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        c_opt.request("OPTIONS", "/api/inbox", headers={"Host": f"127.0.0.1:{port}", "Origin": ext_origin})
                        ro = c_opt.getresponse()
                        ro.read()
                        self.assertEqual(ro.status, 204)
                        self.assertEqual(ro.getheader("Access-Control-Allow-Origin"), ext_origin)
                    finally:
                        c_opt.close()

                    c_post = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        payload = json.dumps(
                            {
                                "title": "Verify Synthesis",
                                "content": "Claim [@smith2024, p. 14]",
                                "kind": "verify_synthesis",
                            }
                        ).encode("utf-8")
                        c_post.request(
                            "POST",
                            "/api/inbox",
                            body=payload,
                            headers={
                                "Host": f"127.0.0.1:{port}",
                                "Origin": ext_origin,
                                "Content-Type": "application/json",
                                "Authorization": "Bearer secret-local-bridge-token",
                            },
                        )
                        rp = c_post.getresponse()
                        data = json.loads(rp.read().decode("utf-8"))
                        self.assertEqual(rp.status, 200)
                        self.assertEqual(data["item"]["kind"], "verify_synthesis")
                    finally:
                        c_post.close()
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
