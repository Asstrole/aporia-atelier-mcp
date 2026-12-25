"""Tests for JSON-RPC stdio MCP protocol and loopback HTTP bridge."""
from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.http_bridge import create_http_server
from aporia_atelier_mcp.mcp_server import AporiaMCPServer
from aporia_atelier_mcp.suite_intel import SUITE_PLUGINS


def _build_fixture_vault(root: Path) -> None:
    obs = root / ".obsidian"
    plugins = obs / "plugins"
    plugins.mkdir(parents=True)
    (obs / "community-plugins.json").write_text(json.dumps([p for p, _, _ in SUITE_PLUGINS]), encoding="utf-8")
    for pid, name, _ in SUITE_PLUGINS:
        d = plugins / pid
        d.mkdir()
        (d / "manifest.json").write_text(json.dumps({"id": pid, "name": name, "version": "1.0.0"}), encoding="utf-8")
    (plugins / "taxonomy-notetaker" / "data.json").write_text(
        json.dumps({"slots": {"slot-1": {"label": "Core"}}, "geminiApiKey": "HIDE_ME"}),
        encoding="utf-8",
    )
    (root / "sample.md").write_text(
        "---\ncitekey: rivera2025\ntct_audit: pass\n---\n"
        "Text ==grounded evidence== #code/alpha\n"
        "<mark data-tnt-slot=\"5\" data-tnt-subcode=\"theory/indexical\">Multiline\nframework claim.</mark>\n"
        "> [!tnt-4] Empirical Result\n> Curators verified 84% of ledgers.\n",
        encoding="utf-8",
    )


class MCPAndHTTPTests(unittest.TestCase):
    def test_stdio_jsonrpc_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            _build_fixture_vault(vault)
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            srv = AporiaMCPServer(cfg)

            requests = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),  # notification -> no reply
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "resources/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": "aporia://suite/palette"}}),
                json.dumps({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "suite_health", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "search_coded_segments", "arguments": {"code": "code/alpha"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 71, "method": "tools/call", "params": {"name": "search_coded_segments", "arguments": {"code": "slot-5"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 72, "method": "tools/call", "params": {"name": "get_pipeline_cohesion_report", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 73, "method": "resources/read", "params": {"uri": "aporia://suite/cohesion"}}),
                json.dumps({"jsonrpc": "2.0", "id": 74, "method": "tools/call", "params": {"name": "get_study_chronicle", "arguments": {}}}),
                json.dumps({"jsonrpc": "2.0", "id": 75, "method": "resources/read", "params": {"uri": "aporia://suite/chronicle"}}),
                json.dumps({"jsonrpc": "2.0", "id": 8, "method": "tools/call", "params": {"name": "create_note", "arguments": {"content": "blocked"}}}),
                json.dumps({"jsonrpc": "2.0", "id": 9, "method": "no/such/method"}),
                "{invalid json",
            ]
            out_buf = io.StringIO()
            srv.run_stdio(io.StringIO("\n".join(requests) + "\n"), out_buf)
            replies = [json.loads(line) for line in out_buf.getvalue().splitlines() if line.strip()]
            by_id = {r["id"]: r for r in replies}

            self.assertEqual(len(replies), 15)  # notification skipped
            self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "aporia-atelier-mcp")
            self.assertEqual(by_id[2]["result"], {})
            self.assertEqual(len(by_id[3]["result"]["tools"]), 33)
            self.assertEqual(len(by_id[4]["result"]["resources"]), 6)
            self.assertNotIn("HIDE_ME", by_id[5]["result"]["contents"][0]["text"])

            health_payload = json.loads(by_id[6]["result"]["content"][0]["text"])
            self.assertEqual(health_payload["enabled_count"], 9)

            segs_payload = json.loads(by_id[7]["result"]["content"][0]["text"])
            self.assertEqual(segs_payload["total"], 1)

            slot5_payload = json.loads(by_id[71]["result"]["content"][0]["text"])
            self.assertEqual(slot5_payload["total"], 1)
            self.assertIn("theory/indexical", slot5_payload["segments"][0]["codes"])

            cohesion_payload = json.loads(by_id[72]["result"]["content"][0]["text"])
            self.assertEqual(cohesion_payload["pipeline_artifacts"]["l0_literature_notes"], 1)
            self.assertEqual(cohesion_payload["pipeline_artifacts"]["l4_provenance_audited_notes"], 1)
            self.assertGreaterEqual(cohesion_payload["pipeline_artifacts"]["l1_active_slots_used"], 2)
            self.assertIn("pipeline_artifacts", by_id[73]["result"]["contents"][0]["text"])
            chron_payload = json.loads(by_id[74]["result"]["content"][0]["text"])
            self.assertTrue(chron_payload["vault_configured"])
            self.assertIn("stored_studies_count", by_id[75]["result"]["contents"][0]["text"])

            self.assertTrue(by_id[8]["result"]["isError"])
            self.assertIn("APORIA_MCP_ALLOW_WRITES=0", by_id[8]["result"]["content"][0]["text"])

            self.assertEqual(by_id[9]["error"]["code"], -32601)
            self.assertEqual(by_id[None]["error"]["code"], -32700)

    def test_http_bridge_auth_cors_and_suite_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            _build_fixture_vault(vault)
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                    "APORIA_MCP_HOST": "127.0.0.1",
                    "APORIA_MCP_PORT": "0",
                    "APORIA_CORS_ORIGIN": "http://127.0.0.1",
                    "APORIA_HTTP_TOKEN": "token-check-123",
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            httpd = create_http_server(cfg)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{httpd.server_port}"
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                # Missing token -> 401
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(f"{base}/api/status", timeout=5)
                try:
                    self.assertEqual(ctx.exception.code, 401)
                    self.assertEqual(ctx.exception.headers.get("Access-Control-Allow-Origin"), "http://127.0.0.1")
                finally:
                    ctx.exception.close()

                # Valid token -> 200 and scoped CORS (never *)
                def get_json(path: str) -> tuple[dict, str]:
                    req = urllib.request.Request(f"{base}{path}", headers={"Authorization": "Bearer token-check-123"})
                    with opener.open(req, timeout=5) as resp:
                        return json.loads(resp.read().decode("utf-8")), resp.headers.get("Access-Control-Allow-Origin") or ""

                status_data, cors = get_json("/api/status")
                self.assertTrue(status_data["ok"])
                self.assertEqual(cors, "http://127.0.0.1")
                self.assertNotEqual(cors, "*")

                health, _ = get_json("/api/suite/health")
                self.assertEqual(health["installed_count"], 9)

                segs, _ = get_json("/api/suite/segments?code=code/alpha")
                self.assertEqual(segs["total"], 1)
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_get_study_chronicle_filtering_history_and_recursive_scrub(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            _build_fixture_vault(vault)
            tpt_dir = vault / ".obsidian" / "plugins" / "taxonomy-pdf-triage"
            (tpt_dir / "chronicle-history.json").write_text(
                json.dumps(
                    {
                        "schema": "aa-chronicle-store-v1",
                        "activeStudyId": "study-a",
                        "settings": {"chronicleVaultFolder": "_Study_Chronicles"},
                        "studies": {
                            "study-a": {
                                "studyId": "study-a",
                                "studyName": "Study A (Dr. Haruka Sato)",
                                "updatedAt": "2026-12-23T12:00:00.000Z",
                                "levels": {
                                    "L0": {"levelCode": "L0", "hasRun": True, "runAt": "2026-12-23T10:00:00.000Z", "headline": "L0 clean", "outputFingerprint": "cfp_0001"},
                                    "L2": {
                                        "levelCode": "L2",
                                        "hasRun": True,
                                        "runAt": "2026-12-23T11:00:00.000Z",
                                        "headline": "Triaged with Dr. Haruka Sato",
                                        "notes": "Token sk-proj-SECRETTOKEN1234567890ABCD",
                                        "highlights": ["AIzaSyFAKEKEY1234567890123456"],
                                        "upstreamSnapshot": {"L0": "cfp_0001"},
                                        "outputFingerprint": "cfp_0002",
                                    },
                                    "L3.5": {
                                        "levelCode": "L3.5",
                                        "hasRun": True,
                                        "runAt": "2026-12-23T11:10:00.000Z",
                                        "headline": "Drafted",
                                        "upstreamSnapshot": {"L2": "cfp_old_l2"},
                                        "outputFingerprint": "cfp_0035",
                                    },
                                    "L4": {
                                        "levelCode": "L4",
                                        "hasRun": True,
                                        "runAt": "2026-12-23T11:20:00.000Z",
                                        "headline": "Audited",
                                        "upstreamSnapshot": {"L0": "cfp_0001", "L3.5": "cfp_0035"},
                                        "outputFingerprint": "cfp_0004",
                                    },
                                },
                            }
                        },
                        "runHistory": [
                            {
                                "runId": "run_l2_1",
                                "studyId": "study-a",
                                "studyName": "Study A",
                                "levelCode": "L2",
                                "runAt": "2026-12-23T11:00:00.000Z",
                                "pinned": True,
                                "headline": "Dr. Haruka Sato reviewed gsk_FAKESECRET1234567890",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            irb_dir = vault / "_IRB_Key_Local_Only"
            irb_dir.mkdir()
            (irb_dir / "pseudonyms.json").write_text(
                json.dumps({"entries": [{"real": "Dr. Haruka Sato", "pseudonym": "[Curator-01]"}]}),
                encoding="utf-8",
            )
            cfg = AporiaConfig.from_env({"OBSIDIAN_VAULT_PATH": str(vault), "ZOTERO_BASE_URL": "http://127.0.0.1:9"})
            srv = AporiaMCPServer(cfg)

            full = json.loads(srv.handle_request({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "get_study_chronicle", "arguments": {"include_history": True}}})["result"]["content"][0]["text"])
            l2_only = json.loads(srv.handle_request({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "get_study_chronicle", "arguments": {"level": "l2"}}})["result"]["content"][0]["text"])

            dumped = json.dumps(full)
            self.assertNotIn("Haruka Sato", dumped)
            self.assertIn("[Curator-01]", dumped)
            self.assertNotIn("sk-proj-", dumped)
            self.assertNotIn("AIzaSyFAKE", dumped)
            self.assertNotIn("gsk_FAKE", dumped)
            self.assertEqual(list(l2_only["study"]["levels"].keys()), ["L2"])
            self.assertEqual(len(full["run_history"]), 1)
            self.assertEqual(full["traffic_lights"]["byLevel"]["L3.5"]["light"], "orange")
            self.assertEqual(full["traffic_lights"]["byLevel"]["L4"]["light"], "orange")


if __name__ == "__main__":
    unittest.main()
