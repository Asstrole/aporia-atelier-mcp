"""Tests for read-only Obsidian & Aporia Atelier Suite intelligence."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.suite_intel import SUITE_PLUGINS, SuiteIntelligence


class SuiteIntelTests(unittest.TestCase):
    def _make_vault(self, root: Path) -> AporiaConfig:
        obs = root / ".obsidian"
        plugins = obs / "plugins"
        plugins.mkdir(parents=True)
        enabled = [pid for pid, _, _ in SUITE_PLUGINS]
        (obs / "community-plugins.json").write_text(json.dumps(enabled), encoding="utf-8")

        for pid, name, _ in SUITE_PLUGINS:
            d = plugins / pid
            d.mkdir()
            (d / "manifest.json").write_text(json.dumps({"id": pid, "name": name, "version": "1.0.0"}), encoding="utf-8")

        (plugins / "taxonomy-notetaker" / "data.json").write_text(
            json.dumps(
                {
                    "slots": {"slot-1": {"label": "Evidence", "color": "#22c55e"}},
                    "softSlot": {"label": "Context"},
                    "activePalettePreset": "Constructivist",
                    "geminiApiKey": "DO_NOT_LEAK_GEMINI",
                    "nested": {"zoteroApiKey": "DO_NOT_LEAK_ZOTERO", "ok": True},
                }
            ),
            encoding="utf-8",
        )
        (plugins / "taxonomy-pdf-triage" / "data.json").write_text(
            json.dumps(
                {
                    "researchProfiles": [
                        {"id": "obj-1", "title": "Provenance Claims", "apiToken": "DO_NOT_LEAK_TOKEN"}
                    ],
                    "savedPacks": [{"id": "pack-1", "name": "Core Pack", "secret": "DO_NOT_LEAK_SECRET"}],
                    "activeStudyPackId": "pack-1",
                    "customTaxonomy": {"slot-2": {"label": "Method"}},
                    "zoteroApiKey": "DO_NOT_LEAK_ZOT_2",
                }
            ),
            encoding="utf-8",
        )

        # Notes with coded segments, code fences, frontmatter, inline code, and memos
        notes = root / "Notes"
        notes.mkdir()
        (notes / "coded.md").write_text(
            "---\n"
            "title: Field Sample\n"
            "tags: [\"#ignored/frontmatter\"]\n"
            "---\n"
            "Line with <mark data-taxonomy=\"slot-1\">Primary claim excerpt</mark> #theme/trust #fff\n"
            "Another ==Secondary pattern== #theme/trust/audit #123456\n"
            "Inline `<mark data-taxonomy=\"slot-2\">ignored inline</mark> #fake/code` stays out.\n"
            "```markdown\n"
            "==Fenced highlight== #fake/fenced\n"
            "```\n"
            "Fallback <mark data-taxonomy=\"slot-3\">Attribute only</mark>\n"
            "Class fallback <mark class=\"hl-slot-2\">Class slot only</mark>\n"
            "> [!memo] Tension on trust\n"
            "> Compare institutional cues with peer verification. #theme/trust\n",
            encoding="utf-8",
        )
        (notes / "memo_standalone.md").write_text(
            "---\n"
            "qs_type: analytical-memo\n"
            "title: \"Materiality Memo\"\n"
            "qs_codes: [\"theme/trust\", \"materiality\"]\n"
            "---\n"
            "Standalone reflection linking archival proof and perceived authenticity.\n",
            encoding="utf-8",
        )
        (notes / "plain.txt").write_text("Plain readable note text.", encoding="utf-8")
        (notes / "binary.bin").write_bytes(b"\x00\x01\x02")
        (notes / "Private Credentials.md").write_text("should be blocked", encoding="utf-8")

        (root / "_Manuscripts").mkdir()
        (root / "_Manuscripts" / "ch1.md").write_text("# Chapter 1", encoding="utf-8")
        (root / "_Triage_Reports").mkdir()
        (root / "_Triage_Reports" / "r1.md").write_text("# Report 1", encoding="utf-8")

        return AporiaConfig.from_env(
            {
                "XDG_DATA_HOME": str(root / "_xdg_data"),
                "XDG_CONFIG_HOME": str(root / "_xdg_cfg"),
                "OBSIDIAN_VAULT_PATH": str(root),
                "ZOTERO_DATA_DIR": str(root / "_no_zotero"),
                "ZOTERO_BASE_URL": "http://127.0.0.1:1",
                "APORIA_MCP_ALLOW_WRITES": "0",
            }
        )

    def test_suite_health_palette_and_objectives_strip_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_vault(Path(tmp))
            suite = SuiteIntelligence(cfg)

            health = suite.inspect_suite_health()
            self.assertTrue(health["vault_exists"])
            self.assertEqual(health["enabled_count"], 9)
            self.assertEqual(health["installed_count"], 9)
            self.assertEqual(health["total_suite_plugins"], 9)

            palette = suite.read_taxonomy_palette()
            self.assertEqual(palette["source"], "taxonomy-notetaker")
            self.assertIn("slots", palette["palette"])
            self.assertNotIn("DO_NOT_LEAK", json.dumps(palette))

            objs = suite.list_research_objectives()
            self.assertEqual(objs["source"], "taxonomy-pdf-triage")
            self.assertEqual(objs["active_pack_id"], "pack-1")
            self.assertEqual(len(objs["objectives"]), 1)
            self.assertEqual(len(objs["saved_packs"]), 1)
            self.assertNotIn("DO_NOT_LEAK", json.dumps(objs))

    def test_coded_segments_memos_and_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_vault(Path(tmp))
            suite = SuiteIntelligence(cfg)

            all_segs = suite.query_coded_segments()
            self.assertEqual(all_segs["total"], 4)
            texts = [s["text"] for s in all_segs["segments"]]
            self.assertIn("Primary claim excerpt", texts)
            self.assertIn("Secondary pattern", texts)
            self.assertIn("Attribute only", texts)
            self.assertIn("Class slot only", texts)
            self.assertNotIn("ignored inline", texts)
            self.assertNotIn("Fenced highlight", texts)
            self.assertNotIn("fff", all_segs["codes_summary"])
            self.assertNotIn("123456", all_segs["codes_summary"])

            filtered = suite.query_coded_segments(code="#theme/trust")
            self.assertEqual(filtered["total"], 2)

            searched = suite.query_coded_segments(query="attribute")
            self.assertEqual(searched["total"], 1)
            self.assertEqual(searched["segments"][0]["codes"], ["slot-3"])

            cls_filtered = suite.query_coded_segments(code="slot-2")
            self.assertEqual(cls_filtered["total"], 1)
            self.assertEqual(cls_filtered["segments"][0]["text"], "Class slot only")

            memos = suite.list_analytical_memos(code="theme/trust")
            self.assertEqual(memos["total"], 2)
            kinds = {m["kind"] for m in memos["memos"]}
            self.assertEqual(kinds, {"standalone", "callout"})

            prov = suite.get_provenance_summary()
            self.assertEqual(prov["manuscript_files"], 1)
            self.assertEqual(prov["triage_reports"], 1)
            self.assertTrue(prov["citation_provenance_installed"])
            self.assertTrue(prov["evidence_loom_installed"])

    def test_read_vault_note_safe_blocks_protected_and_unsupported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._make_vault(Path(tmp))
            suite = SuiteIntelligence(cfg)

            ok = suite.read_vault_note_safe("Notes/plain.txt", max_chars=500)
            self.assertEqual(ok["text"], "Plain readable note text.")

            for bad in (
                ".obsidian/plugins/taxonomy-pdf-triage/data.json",
                "Notes/Private Credentials.md",
                "../outside.md",
                "Notes/binary.bin",
                "Notes/missing.md",
            ):
                with self.assertRaises(ValueError, msg=bad):
                    suite.read_vault_note_safe(bad)

    def test_missing_vault_returns_empty_diagnostics(self) -> None:
        cfg = AporiaConfig.from_env(
            {
                "XDG_DATA_HOME": "/mock/d",
                "XDG_CONFIG_HOME": "/mock/c",
                "ZOTERO_DATA_DIR": "/mock/no-zotero",
                "ZOTERO_BASE_URL": "http://127.0.0.1:1",
            }
        )
        suite = SuiteIntelligence(cfg)
        self.assertFalse(suite.inspect_suite_health()["vault_exists"])
        self.assertEqual(suite.query_coded_segments()["total"], 0)
        self.assertEqual(suite.list_analytical_memos()["total"], 0)
        self.assertFalse(suite.get_provenance_summary()["vault_configured"])

    def test_data_tnt_subcode_and_linked_codes_memo_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            v = Path(td)
            (v / "Coded.md").write_text(
                '<mark data-taxonomy="slot-5">Indexical trace</mark><span data-tnt-subcode="#authenticity/indexical"></span>\n',
                encoding="utf-8",
            )
            (v / "Memo.md").write_text(
                "---\nqs_type: analytical-memo\ntitle: Trace Memo\nlinked_codes: [authenticity/indexical]\n---\n\nMemo prose.\n",
                encoding="utf-8",
            )
            cfg = AporiaConfig.from_env(
                {"XDG_DATA_HOME": td, "XDG_CONFIG_HOME": td, "OBSIDIAN_VAULT_PATH": str(v), "ZOTERO_BASE_URL": ""}
            )
            suite = SuiteIntelligence(cfg)
            segs = suite.query_coded_segments(code="authenticity/indexical")
            self.assertEqual(segs["total"], 1)
            memos = suite.list_analytical_memos(code="authenticity/indexical")
            self.assertEqual(memos["total"], 1)

    def test_b2_w1_ql09_no_double_counting_mark_inside_tnt_callout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            v = Path(td)
            (v / "CalloutWithMarks.md").write_text(
                "---\ncitekey: dillion2024\n---\n\n"
                "> [!tnt-4] Empirical Findings\n"
                '> - <mark class="hl-slot-4">People evaluate artistic authenticity through provenance cues</mark> [p. 14]\n'
                '> - <mark class="hl-slot-4">Second finding inside same callout</mark> [p. 15]\n\n'
                "> [!tnt-7] Plain Callout Without Mark\n"
                "> - Longitudinal field gap [p. 22]\n\n"
                "- <span class=\"tzs-dot\" style=\"color:#FFD400\">●</span> Synced Zotero highlight [p. 3]\n"
                "==Inductive interview excerpt== #authenticity/custody\n",
                encoding="utf-8",
            )
            cfg = AporiaConfig.from_env(
                {"XDG_DATA_HOME": td, "XDG_CONFIG_HOME": td, "OBSIDIAN_VAULT_PATH": str(v), "ZOTERO_BASE_URL": ""}
            )
            suite = SuiteIntelligence(cfg)
            report = suite.get_pipeline_cohesion_report()
            pa = report["pipeline_artifacts"]
            # 2 <mark> + 1 plain [!tnt-7] + 1 ==highlight== = 4 L1 coded segments (zero double-count on [!tnt-4]!)
            self.assertEqual(pa["l1_coded_segments"], 4)
            self.assertEqual(pa["l1_notetaker_coded_segments"], 4)
            # 2 <mark> + 1 ==highlight== = 3 Qualitative Studio (L1.5) segments
            self.assertEqual(pa["l15_qualitative_studio_segments"], 3)
            self.assertEqual(pa["l0_zotero_desk_highlights"], 1)
            self.assertEqual(report["slot_distribution"]["slot-4"], 2)
            self.assertEqual(report["slot_distribution"]["slot-7"], 1)


if __name__ == "__main__":
    unittest.main()
