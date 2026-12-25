"""Tests for Wave C1 (--init wizard, 6 MCP prompts/list workflows) and Wave D1 (IRB shield & audit trail)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from aporia_atelier_mcp.__main__ import build_init_plan, discover_obsidian_vaults
from aporia_atelier_mcp.config import AporiaConfig, is_blocked_vault_path
from aporia_atelier_mcp.mcp_server import AporiaMCPServer


class WaveC1D1Tests(unittest.TestCase):
    def test_init_wizard_hybrid_and_zotero_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            vault = home / "ResearchVault"
            vault.mkdir()
            obs_cfg = home / ".config" / "obsidian"
            obs_cfg.mkdir(parents=True)
            (obs_cfg / "obsidian.json").write_text(
                json.dumps({"vaults": {"abc": {"path": str(vault), "open": True}}}),
                encoding="utf-8",
            )
            zot_dir = home / "Zotero"
            zot_dir.mkdir()
            (zot_dir / "zotero.sqlite").write_bytes(b"SQLite format 3\x00")

            found = discover_obsidian_vaults(home)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]["path"], str(vault))

            hybrid = build_init_plan(mode="hybrid", client="claude", home=home, probe_zotero=False)
            self.assertEqual(hybrid["mode"], "hybrid")
            self.assertEqual(hybrid["config"]["mcpServers"]["aporia-atelier"]["env"]["OBSIDIAN_VAULT_PATH"], str(vault))
            self.assertEqual(hybrid["config"]["mcpServers"]["aporia-atelier"]["env"]["ZOTERO_DATA_DIR"], str(zot_dir))

            zonly = build_init_plan(mode="zotero-only", client="vscode", home=home, probe_zotero=False)
            self.assertIn("servers", zonly["config"])
            self.assertNotIn("OBSIDIAN_VAULT_PATH", zonly["config"]["servers"]["aporia-atelier"]["env"])

    def test_six_mcp_prompts_and_provenance_contract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env({"APORIA_DATA_DIR": tmp + "/d", "APORIA_CONFIG_DIR": tmp + "/c"})
            srv = AporiaMCPServer(cfg)

            init_resp = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertIn("prompts", init_resp["result"]["capabilities"])

            plist = srv.handle_request({"jsonrpc": "2.0", "id": 2, "method": "prompts/list"})
            names = [p["name"] for p in plist["result"]["prompts"]]
            expected = [
                "lit-review-matrix",
                "rebuttal-evidence-pack",
                "viva-defense-grill",
                "codebook-consistency-audit",
                "delta-notebooklm-brief",
                "pre-submission-integrity-check",
            ]
            self.assertEqual(names, expected)

            for idx, pname in enumerate(expected, start=10):
                pget = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "prompts/get",
                        "params": {"name": pname, "arguments": {"topic": "authenticity", "reviewer_critique": "Clarify sampling", "manuscript_path": "Draft.md", "notebook_url": "nb1"}},
                    }
                )
                msg = pget["result"]["messages"][0]["content"]["text"]
                self.assertIn("[p. X | @citekey]", msg)

    def test_irb_key_blocked_and_automatic_scrubbing_plus_audit_trail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            irb_dir = vault / "_IRB_Key_Local_Only"
            irb_dir.mkdir()
            (irb_dir / "pseudonyms.json").write_text(
                json.dumps(
                    {
                        "schema": "aporia-irb-shield-v1",
                        "entries": [
                            {"real": "Dr. Elena Cruz", "pseudonym": "[P04]"},
                            {"real": "St. Jude Gallery", "pseudonym": "[Site-B]"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            (vault / "Interview_04.md").write_text(
                '---\nqs_type: analytical-memo\ntitle: "Memo on Dr. Elena Cruz"\nlinked_codes: [provenance/trust]\n---\n'
                '==Dr. Elena Cruz noted that St. Jude Gallery verifies digital certificates manually.== #provenance/trust\n',
                encoding="utf-8",
            )
            (vault / "Qualitative_Audit_Trail.md").write_text(
                '# Qualitative Audit Trail\n\n'
                '<!-- QS_LEDGER_V1 {"id":"ev1","timestamp":"2026-12-22T01:00:00Z","action":"merge","before":"trust/manual","after":"provenance/trust","affectedSegments":4,"rationale":"Dr. Elena Cruz framing aligned with institutional trust"} -->\n',
                encoding="utf-8",
            )

            self.assertTrue(is_blocked_vault_path("_IRB_Key_Local_Only/pseudonyms.json"))

            cfg = AporiaConfig.from_env(
                {"OBSIDIAN_VAULT_PATH": str(vault), "APORIA_DATA_DIR": tmp + "/d", "APORIA_CONFIG_DIR": tmp + "/c"}
            )
            srv = AporiaMCPServer(cfg)

            # Direct read of IRB key MUST fail closed
            with self.assertRaises(ValueError):
                srv.suite.read_vault_note_safe("_IRB_Key_Local_Only/pseudonyms.json")

            # Normal note read MUST scrub PII automatically
            note = srv.suite.read_vault_note_safe("Interview_04.md")
            self.assertTrue(note["irb_scrubbed"])
            self.assertNotIn("Elena Cruz", note["text"])
            self.assertNotIn("St. Jude Gallery", note["text"])
            self.assertIn("[P04]", note["text"])
            self.assertIn("[Site-B]", note["text"])

            # Coded segments & memos MUST scrub PII automatically
            segs = srv.suite.query_coded_segments(code="provenance/trust")
            self.assertTrue(segs["irb_scrubbed"])
            self.assertNotIn("Elena Cruz", json.dumps(segs))
            self.assertIn("[P04]", json.dumps(segs))

            memos = srv.suite.list_analytical_memos()
            self.assertTrue(memos["irb_scrubbed"])
            self.assertNotIn("Elena Cruz", json.dumps(memos))

            # Audit trail tool & resource MUST parse qs-ledger-v1 and scrub PII
            trail = srv.suite.get_audit_trail()
            self.assertEqual(trail["total"], 1)
            self.assertTrue(trail["irb_scrubbed"])
            self.assertNotIn("Elena Cruz", json.dumps(trail))
            self.assertIn("[P04]", trail["entries"][0]["rationale"])

            res = srv.read_resource("aporia://suite/audit-trail")
            self.assertIn("[P04]", res["contents"][0]["text"])


if __name__ == "__main__":
    unittest.main()
