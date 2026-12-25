"""Battery 03 Wave 2 hardening tests (B3-W2-FA-41)."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.http_bridge import create_http_server
from aporia_atelier_mcp.mcp_server import AporiaMCPServer
from aporia_atelier_mcp.suite_intel import VaultIRBScrubber


class Battery03Wave2McpHardeningTests(unittest.TestCase):
    def test_irb_participants_pseudonyms_and_proto_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            irb_dir = vault / "_IRB_Key_Local_Only"
            irb_dir.mkdir(parents=True)
            (irb_dir / "pseudonyms.json").write_text(
                json.dumps(
                    {
                        "participants": [
                            {"realName": "Maria_Silva", "pseudonym": "P-09"},
                            {"real": "__proto__", "pseudonym": "BAD"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            scrubber = VaultIRBScrubber(vault)
            cleaned, n = scrubber.scrub_text("Interview with Maria Silva and __proto__.")
            self.assertGreaterEqual(n, 1)
            self.assertIn("P-09", cleaned)
            self.assertNotIn("Maria Silva", cleaned)
            self.assertIn("__proto__", cleaned)

    def test_read_resource_scrubs_and_fails_closed_on_corrupt_irb_key(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            irb_dir = vault / "_IRB_Key_Local_Only"
            irb_dir.mkdir(parents=True)
            key_file = irb_dir / "pseudonyms.json"
            key_file.write_text("{broken json", encoding="utf-8")
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:1",
                    "APORIA_DATA_DIR": str(vault / "_data"),
                    "APORIA_CONFIG_DIR": str(vault / "_cfg"),
                }
            )
            srv = AporiaMCPServer(cfg)
            with self.assertRaises(ValueError):
                srv.read_resource("aporia://suite/health")

    def test_http_bridge_security_headers_and_body_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vault = Path(td)
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:1",
                    "APORIA_DATA_DIR": str(vault / "_data"),
                    "APORIA_CONFIG_DIR": str(vault / "_cfg"),
                    "APORIA_MCP_HOST": "127.0.0.1",
                    "APORIA_MCP_PORT": "0",
                }
            )
            mcp = AporiaMCPServer(cfg)
            httpd = create_http_server(cfg, mcp)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn.request("GET", "/api/suite/health", headers={"Host": f"127.0.0.1:{port}"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.getheader("Cache-Control"), "no-store")
                conn.close()

                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn2.request(
                    "POST",
                    "/api/compile",
                    body=b"{}",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Content-Type": "application/json",
                        "Content-Length": "-5",
                    },
                )
                r2 = conn2.getresponse()
                r2.read()
                self.assertGreaterEqual(r2.status, 400)
                conn2.close()

                conn3 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                conn3.request(
                    "POST",
                    "/api/compile",
                    body=b"{}",
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Content-Type": "application/json",
                        "Transfer-Encoding": "chunked",
                    },
                )
                r3 = conn3.getresponse()
                r3.read()
                self.assertGreaterEqual(r3.status, 400)
                conn3.close()
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
