"""Wave 2 Step 08 regression tests covering FA-02, FA-08, FA-22, FA-47, FA-59, FA-66 & XP-15."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.http_bridge import create_http_server
from aporia_atelier_mcp.mcp_server import AporiaMCPServer
from aporia_atelier_mcp.suite_intel import SuiteIntelligence, VaultIRBScrubber, _frontmatter_end


def _write_irb_key(vault: Path, entries: list[dict[str, Any]]) -> None:
    irb_dir = vault / "_IRB_Key_Local_Only"
    irb_dir.mkdir(parents=True, exist_ok=True)
    (irb_dir / "pseudonyms.json").write_text(
        json.dumps({"schema": "aporia-irb-shield-v1", "enabled": True, "entries": entries}),
        encoding="utf-8",
    )


class Wave2Step08RegressionTests(unittest.TestCase):
    def test_fa02_cjk_underscore_and_prefix_shadowing_irb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            _write_irb_key(
                vault,
                [
                    {"real": "佐藤花子", "pseudonym": "[P01]"},
                    {"real": "Maria", "pseudonym": "[P02]"},
                    {"real": "Ann Lee", "pseudonym": "[P03]"},
                    {"real": "Ann", "pseudonym": "[P04]"},
                ],
            )
            scrubber = VaultIRBScrubber(vault)
            out_cjk, n1 = scrubber.scrub_text("昨日佐藤花子さんは美術館を訪れた")
            self.assertEqual(out_cjk, "昨日[P01]さんは美術館を訪れた")
            self.assertEqual(n1, 1)

            out_under, n2 = scrubber.scrub_text("Interview_Maria_01.md")
            self.assertEqual(out_under, "Interview_[P02]_01.md")
            self.assertEqual(n2, 1)

            out_pref, n3 = scrubber.scrub_text("Ann Leeson arrived early while Ann Lee spoke.")
            self.assertEqual(out_pref, "[P04] Leeson arrived early while [P03] spoke.")
            self.assertEqual(n3, 2)

    def test_fa08_central_zotero_tool_irb_pdf_block_and_no_search_oracle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            _write_irb_key(vault, [{"real": "Elena Vance", "pseudonym": "[P01]"}])
            (vault / "Interview_Elena Vance.md").write_text(
                "---\nqs_type: analytical-memo\ntitle: Memo about Elena Vance\n---\n\n==Elena Vance described gallery trust== #authenticity\n",
                encoding="utf-8",
            )
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "APORIA_MCP_ALLOW_WRITES": "1",
                }
            )
            srv = AporiaMCPServer(cfg)

            # 1. Pre-scrub search oracle eliminated: querying real name returns 0, querying pseudonym returns 1
            seg_real = srv.suite.query_coded_segments(query="Elena Vance")
            self.assertEqual(seg_real["total"], 0, "Real participant name must never match as a search oracle")
            seg_pseudo = srv.suite.query_coded_segments(query="[P01]")
            self.assertEqual(seg_pseudo["total"], 1)
            self.assertNotIn("Elena Vance", json.dumps(seg_pseudo))

            memo_real = srv.suite.list_analytical_memos(query="Elena Vance")
            self.assertEqual(memo_real["total"], 0)
            memo_pseudo = srv.suite.list_analytical_memos(query="[P01]")
            self.assertEqual(memo_pseudo["total"], 1)

            # 2. Central tools/call IRB scrubbing on Zotero read tools (search)
            with patch.object(
                srv.zotero,
                "api_get",
                return_value=(
                    [{"key": "ABCD1234", "data": {"itemType": "journalArticle", "title": "Interview with Elena Vance", "creators": [], "date": "2024", "tags": []}}],
                    {},
                ),
            ):
                resp = srv.handle_request(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "search", "arguments": {"query": "interview"}}}
                )
            assert resp is not None
            txt = resp["result"]["content"][0]["text"]
            self.assertNotIn("Elena Vance", txt)
            self.assertIn("[P01]", txt)

            # 3. copy_pdfs=True blocked when IRB Shield is active
            fake_pdf = Path(tmp) / "Elena Vance raw.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4 fake")
            res_pkt = srv.nlm.compile_packet(
                keys=["ABCD1234"],
                copy_pdfs=True,
                packet_name="Elena Vance Packet",
                precompiled={
                    "ABCD1234": {
                        "key": "ABCD1234",
                        "citekey": "elena_vance2024",
                        "title": "Study of Elena Vance",
                        "markdown": "Elena Vance quote.",
                        "fingerprint": "fp1",
                        "word_count": 3,
                        "pdf_paths": [str(fake_pdf)],
                    }
                },
            )
            self.assertTrue(res_pkt["pdfs_blocked_by_irb_shield"])
            self.assertEqual(res_pkt["copied_pdfs"], [])
            self.assertNotIn("Elena Vance", json.dumps(res_pkt))

    def test_fa22_http_writes_require_token_and_block_cross_port_origin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "APORIA_MCP_HOST": "127.0.0.1",
                    "APORIA_MCP_PORT": "0",
                    "APORIA_MCP_ALLOW_WRITES": "1",
                }
            )
            httpd = create_http_server(cfg)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            port = httpd.server_port
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    # Cross-port localhost Origin rejected with 403
                    conn.request("GET", "/api/status", headers={"Host": f"127.0.0.1:{port}", "Origin": "http://localhost:5173"})
                    r1 = conn.getresponse()
                    r1.read()
                    self.assertEqual(r1.status, 403)
                finally:
                    conn.close()

                conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    # Write endpoint blocked with 403 when APORIA_HTTP_TOKEN is unset even if allow_writes=True
                    body = json.dumps({"action": "add", "title": "Untrusted"}).encode("utf-8")
                    conn2.request(
                        "POST",
                        "/api/inbox",
                        body=body,
                        headers={"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"},
                    )
                    r2 = conn2.getresponse()
                    r2.read()
                    self.assertEqual(r2.status, 403)
                finally:
                    conn2.close()
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_fa47_fa59_fa66_xp15_unicode_codes_bom_chronicle_caps_and_qdc_codebooks(self) -> None:
        # BOM frontmatter
        fm, off = _frontmatter_end("\ufeff---\nqs_type: analytical-memo\n---\nbody text")
        self.assertIn("qs_type: analytical-memo", fm)
        self.assertGreater(off, 0)

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            _write_irb_key(vault, [{"real": "Kenji Takahashi", "pseudonym": "[P07]"}])
            # BOM memo + Unicode #codes + deleted-file cache pruning
            note_a = vault / "unicode_note.md"
            note_a.write_text(
                "\ufeff---\nqs_type: analytical-memo\ntitle: Japanese Methods\n---\n\n==重要な発見== #方法論/質的 #café/naïve\n",
                encoding="utf-8",
            )
            # .qdc codebook with real participant name
            qda_dir = vault / "_QDA_Exports"
            qda_dir.mkdir()
            (qda_dir / "codebook.qdc").write_text(
                '<?xml version="1.0" encoding="utf-8"?><CodeBook><Codes><Code guid="g1" name="Kenji Takahashi"><Description>Notes on Kenji Takahashi</Description></Code></Codes></CodeBook>',
                encoding="utf-8",
            )
            # Non-.md file for FA-66 study_path validation
            (vault / "not_markdown.txt").write_text("hello", encoding="utf-8")

            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                }
            )
            si = SuiteIntelligence(cfg)
            segs = si.query_coded_segments()
            self.assertEqual(segs["total"], 1)
            self.assertIn("方法論/質的", segs["segments"][0]["codes"])
            self.assertIn("café/naïve", segs["segments"][0]["codes"])

            memos = si.list_analytical_memos()
            self.assertEqual(memos["total"], 1)

            # Prune cache when file disappears
            note_a.unlink()
            segs_after = si.query_coded_segments()
            self.assertEqual(segs_after["total"], 0)
            self.assertNotIn("unicode_note.md", si._seg_file_cache)

            # FA-66 study_path rejects non-.md
            with self.assertRaises(ValueError):
                si.get_study_chronicle(study_path="not_markdown.txt")

            # XP-15 read_qdc_codebooks parses XML & IRB-scrubs participant names
            qdcs = si.read_qdc_codebooks()
            self.assertEqual(len(qdcs), 1)
            self.assertEqual(qdcs[0]["code_count"], 1)
            self.assertNotIn("Kenji Takahashi", json.dumps(qdcs))
            self.assertIn("[P07]", json.dumps(qdcs))


if __name__ == "__main__":
    unittest.main()
