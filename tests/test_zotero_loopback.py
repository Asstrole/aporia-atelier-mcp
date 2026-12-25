"""Unit tests for v1.1.0 Vault-Free Zotero Desktop Loopback Suite Intelligence."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.suite_intel import SuiteIntelligence


class _MockZoteroSuiteHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802
        if not self.path.startswith("/aporia-atelier/suite"):
            self.send_response(404)
            self.end_headers()
            return
        payload = {
            "plugin_active": True,
            "zotero_running": True,
            "suite_version": "1.31.0",
            "apiKey": "SHOULD_BE_STRIPPED",
            "plugins": [
                {"id": "zotero-taxonomy-notetaker", "name": "Taxonomy Note-Taker", "layer": 1, "version": "1.15.0"},
                {"id": "zotero-taxonomy-triage", "name": "Taxonomy Triage", "layer": 2, "version": "1.31.0"},
            ],
            "palette": [
                {"num": "1", "hex": "#FFD400", "name": "Yellow", "label": "Noteworthy"},
                {"num": "4", "hex": "#5FB236", "name": "Green", "label": "Results & Findings"},
            ],
            "objectives": [
                {
                    "id": "obj-prov",
                    "name": "Provenance & Trust",
                    "objective": "Examine how provenance seals shape archival trust.",
                    "lenses": ["provenance", "aura"],
                    "secretToken": "MUST_STRIP",
                }
            ],
            "coded_segments": [
                {
                    "itemKey": "ITEM0001",
                    "citekey": "rivera2025",
                    "title": "Archival Seals",
                    "year": "2025",
                    "page": "14",
                    "slot": "4",
                    "slotName": "Green",
                    "color": "#5FB236",
                    "text": "Provenance seals anchored buyer confidence across digital editions.",
                    "comment": "",
                    "isAi": False,
                    "zoteroUri": "zotero://open-pdf/library/items/ATT00001?page=14&annotation=ANN00001",
                }
            ],
        }
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ZoteroLoopbackFallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _MockZoteroSuiteHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_vault_free_zotero_only_intelligence_and_secret_stripping(self) -> None:
        cfg = AporiaConfig.from_env(
            {
                "ZOTERO_BASE_URL": f"http://127.0.0.1:{self.port}",
                "APORIA_DATA_DIR": self.tmp.name,
                "APORIA_CONFIG_DIR": self.tmp.name,
            }
        )
        intel = SuiteIntelligence(cfg)

        health = intel.inspect_suite_health()
        self.assertFalse(health["vault_exists"])
        self.assertTrue(health["zotero_running"])
        self.assertEqual(len(health["zotero_suite_plugins"]), 2)

        pal = intel.read_taxonomy_palette()
        self.assertEqual(pal["source"], "zotero-loopback")
        self.assertEqual(len(pal["palette"]["slots"]), 2)

        objs = intel.list_research_objectives()
        self.assertEqual(objs["source"], "zotero-loopback")
        self.assertEqual(len(objs["objectives"]), 1)
        self.assertNotIn("secretToken", objs["objectives"][0])

        segs = intel.query_coded_segments(query="confidence")
        self.assertEqual(segs["total"], 1)
        self.assertEqual(segs["segments"][0]["origin"], "zotero-pdf-annotation")
        self.assertEqual(segs["segments"][0]["page"], "14")


if __name__ == "__main__":
    unittest.main()
