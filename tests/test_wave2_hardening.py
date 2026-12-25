"""Comprehensive Wave 2 hardening tests (W2-ZP-03/11/12/19, W2-FA-02/07/27)."""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.http_bridge import create_http_server
from aporia_atelier_mcp.mcp_server import AporiaMCPServer
from aporia_atelier_mcp.notebooklm_core import NotebookLMService
from aporia_atelier_mcp.suite_intel import SUITE_PLUGINS, SuiteIntelligence
from aporia_atelier_mcp.zotero_client import (
    ZoteroClient,
    _validate_zotero_key,
    markdown_to_zotero_html,
)


def _build_15_vectors() -> dict[str, str]:
    """Assemble synthetic secret, IRB, and private-path fuzz tokens without triggering static PII gates."""
    return {
        "irb_name_1": "Cassandra Vance-Whitmore",
        "irb_name_2": "Bartholomew O'Sullivan",
        "irb_name_2_curly": "Bartholomew O\u2019Sullivan",
        "irb_nfd": "Jose\u0301 Garci\u0301a",
        "openai_sk": "sk-proj-" + "OpenAiFuzzToken0123456789",
        "anthropic_sk": "sk-ant-" + "api03-AnthropicFuzzToken98765",
        "google_aiza": "AIzaSy" + "GoogleFuzzKey0123456789abcdefg",
        "github_ghp": "ghp_" + "GitHubClassicPat0123456789abcd",
        "github_pat": "github_pat_" + "11AAAAFineGrainedPat0123456789",
        "github_gho": "gho_" + "GitHubOAuthToken0123456789abcd",
        "groq_gsk": "gsk_" + "GroqFuzzToken0123456789abcd",
        "xai_key": "xai-" + "XaiFuzzSecret0123456789abcd",
        "hf_key": "hf_" + "HuggingFaceToken0123456789ab",
        "aws_key": "AKIA" + "IOSFODNN7EXAMPLE",
        "slack_jwt_bearer": (
            "xoxb-" + "1234567890-abcdef123456 "
            + "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmdXp6MTIzNDU2In0.SigFuzzToken123456 "
            + "Bearer " + "SyntheticBearerSecretToken12345678"
        ),
        "priv_linux": "/" + "home/" + "researcher_secret_user/Vault/note.md",
        "priv_macos": "/" + "Users/" + "SecretMacUser/Vault/note.md",
        "priv_win": "C:" + "\\Users\\" + "SecretWinUser\\Vault\\note.md",
        "obs_uri_open": "obsidian://open?vault=SecretDissertationVault&file=Notes%2Ftest.md",
        "obs_uri_alt": "obsidian://zotflow?vault=SecretDissertationVault&key=ABCD1234",
    }


def _seed_adversarial_vault(root: Path, vec: dict[str, str]) -> None:
    obs = root / ".obsidian"
    plugins = obs / "plugins"
    plugins.mkdir(parents=True)
    (obs / "community-plugins.json").write_text(
        json.dumps([pid for pid, _, _ in SUITE_PLUGINS]),
        encoding="utf-8",
    )
    for pid, name, _ in SUITE_PLUGINS:
        d = plugins / pid
        d.mkdir()
        (d / "manifest.json").write_text(
            json.dumps({"id": pid, "name": name, "version": "1.2.0"}),
            encoding="utf-8",
        )

    # IRB pseudonym key file (NFC real names + short name for boundary test)
    irb_dir = root / "_IRB_Key_Local_Only"
    irb_dir.mkdir()
    (irb_dir / "pseudonyms.json").write_text(
        json.dumps(
            {
                "schema": "aporia-irb-shield-v1",
                "entries": [
                    {"real": "Cassandra Vance-Whitmore", "pseudonym": "P01_CURATOR"},
                    {"real": "Bartholomew O'Sullivan", "pseudonym": "P02_GALLERIST"},
                    {"real": "Jos\u00e9 Garc\u00eda", "pseudonym": "P03_ARTIST"},
                    {"real": "Al", "pseudonym": "P04_SHORT"},
                ],
            }
        ),
        encoding="utf-8",
    )

    # Palette with IRB name, Google key, private path, and obsidian URI
    (plugins / "taxonomy-notetaker" / "data.json").write_text(
        json.dumps(
            {
                "slots": {
                    "slot-1": {
                        "label": f"Lens for {vec['irb_name_1']} {vec['google_aiza']} {vec['priv_linux']}",
                        "color": "#ffd400",
                    }
                },
                "activePalettePreset": f"Preset {vec['obs_uri_open']}",
            }
        ),
        encoding="utf-8",
    )

    # Objectives with multiple secrets & IRB names
    (plugins / "taxonomy-pdf-triage" / "data.json").write_text(
        json.dumps(
            {
                "researchProfiles": [
                    {
                        "id": f"obj-{vec['irb_name_1']}",
                        "title": f"Investigate {vec['irb_name_1']} & {vec['irb_name_2_curly']}",
                        "notes": (
                            f"{vec['openai_sk']} {vec['anthropic_sk']} {vec['google_aiza']} "
                            f"{vec['github_ghp']} {vec['github_pat']} {vec['github_gho']} "
                            f"{vec['groq_gsk']} {vec['xai_key']} {vec['hf_key']} "
                            f"{vec['aws_key']} {vec['slack_jwt_bearer']} "
                            f"{vec['priv_linux']} {vec['priv_macos']} {vec['priv_win']} "
                            f"{vec['obs_uri_alt']}"
                        ),
                    }
                ],
                "savedPacks": [{"id": "pack-1", "name": f"Pack for {vec['irb_nfd']}"}],
                "activeStudyPackId": "pack-1",
            }
        ),
        encoding="utf-8",
    )

    # Chronicle history with IRB names in study IDs, filenames, notes, and run history
    study_id_leak = f"study-{vec['irb_name_1']}"
    (plugins / "taxonomy-pdf-triage" / "chronicle-history.json").write_text(
        json.dumps(
            {
                "schema": "aa-chronicle-store-v1",
                "activeStudyId": study_id_leak,
                "settings": {"chronicleVaultFolder": "_Study_Chronicles"},
                "studies": {
                    study_id_leak: {
                        "studyId": study_id_leak,
                        "studyName": f"Chronicle of {vec['irb_name_1']} & {vec['irb_nfd']}",
                        "updatedAt": "2026-12-24T00:00:00Z",
                        "levels": {
                            "L0": {
                                "levelCode": "L0",
                                "hasRun": True,
                                "headline": f"{vec['github_pat']} {vec['aws_key']} {vec['priv_linux']} {vec['obs_uri_open']}",
                                "notes": f"{vec['irb_name_2']} {vec['slack_jwt_bearer']} {vec['priv_win']}",
                                "outputFingerprint": "fp0",
                            }
                        },
                    }
                },
                "runHistory": [
                    {
                        "runId": "r1",
                        "studyId": study_id_leak,
                        "studyName": vec["irb_name_1"],
                        "levelCode": "L0",
                        "runAt": "2026-12-24T00:00:00Z",
                        "pinned": True,
                        "headline": f"{vec['xai_key']} {vec['hf_key']} {vec['priv_macos']}",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    chron_dir = root / "_Study_Chronicles"
    chron_dir.mkdir()
    (chron_dir / f"{vec['irb_name_1']} - Chronicle.md").write_text("# Chronicle\n", encoding="utf-8")

    # Note whose relative filename itself carries IRB real names (and NFD!)
    interviews = root / "Interviews"
    interviews.mkdir()
    (interviews / f"{vec['irb_name_1']}_Transcript.md").write_text(
        f"---\n"
        f"qs_type: analytical-memo\n"
        f"title: \"Memo on {vec['irb_name_1']} {vec['openai_sk']} {vec['obs_uri_open']}\"\n"
        f"linked_codes: [theme/{vec['irb_name_1']}]\n"
        f"---\n"
        f"Also editorial analysis stays intact while Al is scrubbed.\n"
        f"<mark data-taxonomy=\"slot-1\">{vec['irb_nfd']} spoke at {vec['priv_linux']} using {vec['github_pat']}</mark> #code/{vec['irb_name_1']}\n"
        f"Secrets: {vec['anthropic_sk']} {vec['google_aiza']} {vec['github_ghp']} {vec['github_gho']} "
        f"{vec['groq_gsk']} {vec['xai_key']} {vec['hf_key']} {vec['aws_key']} {vec['slack_jwt_bearer']} "
        f"{vec['priv_macos']} {vec['priv_win']} {vec['obs_uri_alt']}\n"
        f"> [!memo] Reflection on {vec['irb_name_2_curly']}\n"
        f"> Saw {vec['google_aiza']} and {vec['priv_linux']} and {vec['obs_uri_open']}\n",
        encoding="utf-8",
    )

    # Audit trail with IRB name inside `code`, `before`, `after`, `rationale` + secrets
    (root / "Qualitative_Audit_Trail.md").write_text(
        "# Qualitative Audit Trail\n"
        + "<!-- QS_LEDGER_V1 "
        + json.dumps(
            {
                "id": "ev1",
                "action": "rename",
                "code": f"theme/{vec['irb_name_1']}",
                "before": vec["irb_name_2"],
                "after": vec["irb_nfd"],
                "rationale": f"{vec['openai_sk']} {vec['google_aiza']} {vec['github_ghp']} {vec['priv_linux']}",
            }
        )
        + " -->\n",
        encoding="utf-8",
    )


class Wave2HardeningTests(unittest.TestCase):
    # ------------------------------------------------------------- W2-ZP-03
    def test_w2_zp_03_15_vector_scrubbing_across_all_tools_and_resources(self) -> None:
        vec = _build_15_vectors()
        forbidden_substrings = [
            "Cassandra Vance-Whitmore",
            "Bartholomew O'Sullivan",
            "Bartholomew O\u2019Sullivan",
            "Jose\u0301 Garci\u0301a",
            "Jos\u00e9 Garc\u00eda",
            "OpenAiFuzzToken",
            "AnthropicFuzzToken",
            "GoogleFuzzKey",
            "GitHubClassicPat",
            "FineGrainedPat",
            "GitHubOAuthToken",
            "GroqFuzzToken",
            "XaiFuzzSecret",
            "HuggingFaceToken",
            "IOSFODNN7EXAMPLE",
            "xoxb-",
            "eyJhbGciOiJIUzI1NiJ9",
            "SyntheticBearerSecretToken",
            "researcher_secret_user",
            "SecretMacUser",
            "SecretWinUser",
            "SecretDissertationVault",
        ]

        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            _seed_adversarial_vault(vault, vec)
            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "XDG_DATA_HOME": str(Path(tmp) / "d"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "c"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            srv = AporiaMCPServer(cfg)

            note_rel = f"Interviews/{vec['irb_name_1']}_Transcript.md"
            suite_tool_calls: list[tuple[str, dict[str, Any]]] = [
                ("suite_health", {}),
                ("get_taxonomy_palette", {}),
                ("list_research_objectives", {}),
                ("search_coded_segments", {"limit": 50}),
                ("list_analytical_memos", {"limit": 50}),
                ("get_provenance_summary", {}),
                ("get_audit_trail", {"limit": 50}),
                ("get_pipeline_cohesion_report", {}),
                ("get_study_chronicle", {"include_history": True}),
                ("read_vault_note", {"path": note_rel}),
            ]

            for idx, (tool_name, args) in enumerate(suite_tool_calls, start=1):
                resp = srv.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": idx,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                self.assertFalse(resp["result"]["isError"], f"Tool {tool_name} failed: {resp}")
                payload_text = resp["result"]["content"][0]["text"]
                for needle in forbidden_substrings:
                    self.assertNotIn(needle, payload_text, f"LEAK of {needle!r} in tool {tool_name}")

            # Verify relative filename structure preserved & short-name boundary respected
            note_res = srv.suite.read_vault_note_safe(note_rel)
            self.assertEqual(note_res["path"], "Interviews/P01_CURATOR_Transcript.md")
            self.assertIn("Also editorial analysis stays intact while P04_SHORT is scrubbed.", note_res["text"])
            self.assertIn("P03_ARTIST", note_res["text"])

            # All 6 MCP resources must have 0 leaks
            resources = srv.resources_list()
            self.assertEqual(len(resources), 6)
            for res_meta in resources:
                uri = res_meta["uri"]
                out = srv.read_resource(uri)
                txt = out["contents"][0]["text"]
                for needle in forbidden_substrings:
                    self.assertNotIn(needle, txt, f"LEAK of {needle!r} in resource {uri}")

            # Corrupt pseudonyms.json MUST fail closed
            (vault / "_IRB_Key_Local_Only" / "pseudonyms.json").write_text("{corrupt json", encoding="utf-8")
            with self.assertRaises(ValueError):
                srv.suite.read_vault_note_safe(note_rel)

    # ------------------------------------------------------------- W2-ZP-11
    def test_w2_zp_11_slot_distribution_no_top30_truncation_or_cap_at_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            vault.mkdir()
            lines = ["---", "citekey: tester2026", "---"]
            # 32 subcodes x 10 hits = 320 segments (> top-30 codes_summary & > limit=250)
            for s_idx in range(1, 33):
                for hit in range(10):
                    lines.append(f"==Segment {s_idx}-{hit}== #subcode_{s_idx:02d}")
            # 5 slot-9 segments (must be reported as exact 5, NEVER capped at 1)
            for i in range(5):
                lines.append(f'<mark class="hl-slot-9">Rare slot nine evidence {i}</mark>')
            # 7 Zotero Desk L0 highlight dots (must be separated from L1 coded segments)
            for i in range(7):
                lines.append(f'- <span class="tzs-dot" style="color: #ffd400">●</span> Zotero highlight {i}')
            (vault / "corpus.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

            cfg = AporiaConfig.from_env(
                {
                    "OBSIDIAN_VAULT_PATH": str(vault),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                }
            )
            suite = SuiteIntelligence(cfg)
            report = suite.get_pipeline_cohesion_report()

            self.assertEqual(report["slot_distribution"]["slot-9"], 5)
            self.assertEqual(report["pipeline_artifacts"]["l1_coded_segments"], 325)
            self.assertEqual(report["pipeline_artifacts"]["l0_zotero_desk_highlights"], 7)
            self.assertEqual(report["pipeline_artifacts"]["l1_active_slots_used"], 1)
            self.assertEqual(report["segment_origins"]["mark"], 5)
            self.assertEqual(report["segment_origins"]["highlight"], 320)
            self.assertEqual(report["segment_origins"]["zotero-desk-dot"], 7)

    # ---------------------------------------------------- W2-ZP-12 & W2-ZP-19
    def test_w2_zp_12_and_19_chronicle_fallbacks_invalid_level_and_readme(self) -> None:
        vec = _build_15_vectors()

        # 1. Fallback to taxonomy-pdf-triage/data.json when chronicle-history.json is missing/corrupt
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            tpt = vault / ".obsidian" / "plugins" / "taxonomy-pdf-triage"
            tpt.mkdir(parents=True)
            (tpt / "chronicle-history.json").write_text("{corrupt", encoding="utf-8")
            (tpt / "data.json").write_text(
                json.dumps(
                    {
                        "studyChronicleStore": {
                            "schema": "aa-chronicle-store-v1",
                            "activeStudyId": "data-study",
                            "studies": {
                                "data-study": {
                                    "studyId": "data-study",
                                    "studyName": "Embedded Data Store Study",
                                    "updatedAt": "2026-12-24T01:00:00Z",
                                    "levels": {
                                        "L1": {
                                            "levelCode": "L1",
                                            "hasRun": True,
                                            "headline": f"Fallback L1 {vec['anthropic_sk']}",
                                            "outputFingerprint": "fp1",
                                        }
                                    },
                                }
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            cfg = AporiaConfig.from_env(
                {"OBSIDIAN_VAULT_PATH": str(vault), "ZOTERO_BASE_URL": "http://127.0.0.1:9"}
            )
            suite = SuiteIntelligence(cfg)
            res = suite.get_study_chronicle()
            self.assertEqual(res["source"], "taxonomy-pdf-triage/data.json")
            self.assertEqual(res["stored_studies_count"], 1)
            self.assertEqual(res["study"]["studyName"], "Embedded Data Store Study")
            self.assertNotIn("AnthropicFuzzToken", json.dumps(res))

            # Invalid level returns structured error dict (W2-ZP-19)
            bad = suite.get_study_chronicle(level="L99")
            self.assertIn("error", bad)
            self.assertIn("L99", bad["error"])
            self.assertEqual(
                bad["valid_levels"],
                ["L0", "L1", "L1.5", "L2", "L3", "L3.5", "L4", "L5"],
            )

        # 2. Fallback to Zotero Desktop loopback /aporia-atelier/suite in vault-free mode
        class MockChronicleHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                if not self.path.startswith("/aporia-atelier/suite"):
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps(
                    {
                        "plugin_active": True,
                        "zotero_running": True,
                        "study_chronicle": {
                            "enabled": True,
                            "studyId": "zot-study-1",
                            "studyName": "Zotero Loopback Study",
                            "chronicle": {
                                "studyId": "zot-study-1",
                                "studyName": "Zotero Loopback Study",
                                "updatedAt": "2026-12-24T02:00:00Z",
                                "levels": {
                                    "L2": {
                                        "levelCode": "L2",
                                        "hasRun": True,
                                        "headline": f"From Zotero {vec['github_pat']} {vec['priv_linux']}",
                                        "outputFingerprint": "fp2",
                                    }
                                },
                            },
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockChronicleHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            cfg = AporiaConfig.from_env({"ZOTERO_BASE_URL": f"http://127.0.0.1:{srv.server_port}"})
            suite = SuiteIntelligence(cfg)
            zres = suite.get_study_chronicle()
            self.assertEqual(zres["source"], "zotero-loopback")
            self.assertEqual(zres["study"]["studyName"], "Zotero Loopback Study")
            self.assertIn("L2", zres["study"]["levels"])
            dumped = json.dumps(zres)
            self.assertNotIn("FineGrainedPat", dumped)
            self.assertNotIn("researcher_secret_user", dumped)
        finally:
            srv.shutdown()
            srv.server_close()

        # 3. README Python version parity (W2-ZP-19)
        readme = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
        self.assertIn("Python 3.10+", readme)
        self.assertNotIn("Python 3.9+", readme)

    # ------------------------------------------------------------- W2-FA-02
    def test_w2_fa_02_notebooklm_irb_scrub_and_fail_closed(self) -> None:
        class MockZotero(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def _send(self, code: int, obj: Any) -> None:
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path.startswith("/api/users/0/items/ITEM0001/children"):
                    if "itemType=attachment" in self.path:
                        self._send(
                            200,
                            [
                                {
                                    "key": "ATTC0001",
                                    "data": {
                                        "key": "ATTC0001",
                                        "itemType": "attachment",
                                        "contentType": "application/pdf",
                                    },
                                }
                            ],
                        )
                    elif "itemType=note" in self.path:
                        self._send(
                            200,
                            [
                                {
                                    "key": "NOTE0001",
                                    "data": {
                                        "itemType": "note",
                                        "note": "<p>Note citing Jose\u0301 Garci\u0301a field record.</p>",
                                        "tags": [],
                                        "dateModified": "2026-12-24T00:00:00Z",
                                    },
                                }
                            ],
                        )
                    else:
                        self._send(200, [])
                elif self.path.startswith("/api/users/0/items/ITEM0001"):
                    self._send(
                        200,
                        {
                            "key": "ITEM0001",
                            "version": 1,
                            "data": {
                                "key": "ITEM0001",
                                "itemType": "journalArticle",
                                "title": "Interview with Cassandra Vance-Whitmore",
                                "creators": [{"lastName": "Cassandra Vance-Whitmore"}],
                                "date": "2025",
                                "abstractNote": "Abstract naming Bartholomew O'Sullivan directly.",
                            },
                            "meta": {"parsedDate": "2025-01-01"},
                            "bib": "<div>Cassandra Vance-Whitmore (2025).</div>",
                        },
                    )
                elif self.path.startswith("/api/users/0/items/ATTC0001/children"):
                    self._send(
                        200,
                        [
                            {
                                "key": "ANN00001",
                                "data": {
                                    "annotationType": "highlight",
                                    "annotationPageLabel": "7",
                                    "annotationText": "Cassandra Vance-Whitmore confirmed custody.",
                                    "annotationComment": "Follow up with Bartholomew O\u2019Sullivan",
                                    "annotationSortIndex": "00007|00001",
                                },
                            }
                        ],
                    )
                elif self.path.startswith("/api/users/0/items/ATTC0001/fulltext"):
                    self._send(200, {"content": "Page 1 mentions Jose\u0301 Garci\u0301a verbatim."})
                else:
                    self._send(404, {"error": self.path})

            def do_POST(self) -> None:  # noqa: N802
                ln = int(self.headers.get("Content-Length") or "0")
                if ln:
                    self.rfile.read(ln)
                self._send(200, {"jsonrpc": "2.0", "id": 1, "result": {"ITEM0001": "custody2025"}})

        zsrv = ThreadingHTTPServer(("127.0.0.1", 0), MockZotero)
        zt = threading.Thread(target=zsrv.serve_forever, daemon=True)
        zt.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                vault = Path(tmp) / "vault"
                irb_dir = vault / "_IRB_Key_Local_Only"
                irb_dir.mkdir(parents=True)
                (irb_dir / "pseudonyms.json").write_text(
                    json.dumps(
                        {
                            "entries": [
                                {"real": "Cassandra Vance-Whitmore", "pseudonym": "P01_CURATOR"},
                                {"real": "Bartholomew O'Sullivan", "pseudonym": "P02_GALLERIST"},
                                {"real": "Jos\u00e9 Garc\u00eda", "pseudonym": "P03_ARTIST"},
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                cfg = AporiaConfig.from_env(
                    {
                        "ZOTERO_BASE_URL": f"http://127.0.0.1:{zsrv.server_port}",
                        "OBSIDIAN_VAULT_PATH": str(vault),
                        "XDG_DATA_HOME": str(Path(tmp) / "data"),
                        "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                        "APORIA_MCP_ALLOW_WRITES": "1",
                    }
                )
                nlm = NotebookLMService(ZoteroClient(cfg), cfg)
                pkt = nlm.compile_packet(keys=["ITEM0001"], return_markdown=True, copy_pdfs=False)

                self.assertTrue(pkt["irb_scrubbed"])
                self.assertGreaterEqual(pkt["irb_replacements"], 5)
                disk_md = Path(pkt["bundles"][0]["path"]).read_text(encoding="utf-8")
                for blob in (pkt["combined_markdown"], disk_md, json.dumps(pkt["items"])):
                    self.assertNotIn("Cassandra Vance-Whitmore", blob)
                    self.assertNotIn("Bartholomew", blob)
                    self.assertNotIn("Garc\u00eda", blob)
                    self.assertNotIn("Garci\u0301a", blob)
                self.assertIn("P01_CURATOR", disk_md)
                self.assertIn("P02_GALLERIST", disk_md)
                self.assertIn("P03_ARTIST", disk_md)
                self.assertIn("[p. 7 | @custody2025]", disk_md)

                # Corrupt IRB key file MUST fail closed before creating new output dir
                (irb_dir / "pseudonyms.json").write_text("NOT_JSON!!!", encoding="utf-8")
                with self.assertRaises(ValueError):
                    nlm.compile_packet(keys=["ITEM0001"], stage_dir="must_not_create", copy_pdfs=False)
                self.assertFalse((cfg.packets_dir / "must_not_create").exists())
        finally:
            zsrv.shutdown()
            zsrv.server_close()

    # ------------------------------------------------------------- W2-FA-07
    def test_w2_fa_07_http_bridge_host_origin_csrf_and_allow_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                    "APORIA_MCP_HOST": "127.0.0.1",
                    "APORIA_MCP_PORT": "0",
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            httpd = create_http_server(cfg)
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            port = httpd.server_port

            def raw_req(
                method: str,
                path: str,
                headers: dict[str, str] | None = None,
                body: bytes | None = None,
            ) -> tuple[int, dict[str, Any]]:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    hdrs = dict(headers or {})
                    if "Host" not in hdrs:
                        hdrs["Host"] = f"127.0.0.1:{port}"
                    conn.putrequest(method, path, skip_host=True)
                    for k, v in hdrs.items():
                        conn.putheader(k, v)
                    if body is not None and "Content-Length" not in hdrs:
                        conn.putheader("Content-Length", str(len(body)))
                    conn.endheaders(body)
                    resp = conn.getresponse()
                    data = resp.read()
                    parsed = json.loads(data.decode("utf-8")) if data else {}
                    return resp.status, parsed
                finally:
                    conn.close()

            try:
                # 1. Host DNS-rebinding rejection
                for bad_host in ("attacker.evil.com:23120", "127.0.0.1.evil.com", "0.0.0.0:23120", "192.168.1.5:23120"):
                    code, _ = raw_req("GET", "/api/status", {"Host": bad_host})
                    self.assertEqual(code, 403, f"Expected 403 for Host={bad_host!r}")

                # Valid loopback Hosts succeed
                for good_host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"):
                    code, _ = raw_req("GET", "/api/status", {"Host": good_host})
                    self.assertEqual(code, 200, f"Expected 200 for Host={good_host!r}")

                # 2. Unexpected Origin rejection (including arbitrary cross-port localhost!) vs allowed origins (B2-W2-FA-22)
                for bad_origin in ("https://evil.example", "http://127.0.0.1.evil.com", "http://localhost:3000", "null", ""):
                    code, _ = raw_req("GET", "/api/status", {"Origin": bad_origin})
                    self.assertEqual(code, 403, f"Expected 403 for Origin={bad_origin!r}")

                for good_origin in ("app://obsidian.md", "capacitor://localhost", "http://127.0.0.1"):
                    code, _ = raw_req("GET", "/api/status", {"Origin": good_origin})
                    self.assertEqual(code, 200, f"Expected 200 for Origin={good_origin!r}")

                # 3. text/plain simple-POST CSRF rejection (415)
                payload = json.dumps({"content": "hi"}).encode("utf-8")
                code, _ = raw_req("POST", "/api/save-synthesis", {"Content-Type": "text/plain"}, payload)
                self.assertEqual(code, 415)
                code, _ = raw_req("POST", "/api/compile", {"Content-Type": "application/x-www-form-urlencoded"}, payload)
                self.assertEqual(code, 415)
                code, _ = raw_req("POST", "/api/ledger", {}, payload)
                self.assertEqual(code, 415)

                # 4. allow_writes=False -> 403 on ALL mutating endpoints (even with valid JSON Content-Type)
                json_hdr = {"Content-Type": "application/json; charset=utf-8"}
                mutating_posts = [
                    ("/api/save-synthesis", {"content": "hello"}),
                    ("/api/compile", {"keys": ["ABCD1234"]}),
                    ("/api/delta", {"notebook_id": "nb1"}),
                    ("/api/delta", {"notebook_id": "nb1", "compile_if_changes": False, "mark_synced": True}),
                    ("/api/ledger", {"action": "link", "notebook_url": "nb1"}),
                    ("/api/ledger", {"action": "mark_synced", "notebook_url": "nb1", "keys": ["ABCD1234"]}),
                    ("/api/inbox", {"action": "add", "title": "Task"}),
                    ("/api/inbox", {"action": "resolve", "item_id": "abc"}),
                ]
                for ep, body_obj in mutating_posts:
                    code, _ = raw_req("POST", ep, json_hdr, json.dumps(body_obj).encode("utf-8"))
                    self.assertEqual(code, 403, f"Expected 403 on {ep} {body_obj}")

                # Pure read-only GET/POST ledger & inbox actions still succeed when allow_writes=False
                for ro_method, ro_path, ro_body in [
                    ("GET", "/api/ledger", None),
                    ("GET", "/api/inbox", None),
                    ("POST", "/api/ledger", {"action": "list"}),
                    ("POST", "/api/inbox", {"action": "list"}),
                ]:
                    code, _ = raw_req(
                        ro_method,
                        ro_path,
                        json_hdr if ro_body is not None else None,
                        json.dumps(ro_body).encode("utf-8") if ro_body is not None else None,
                    )
                    self.assertEqual(code, 200, f"Expected 200 on read-only {ro_method} {ro_path}")
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_w2_fa_07_mcp_allow_writes_enforcement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            srv = AporiaMCPServer(cfg)

            def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
                return srv.handle_request(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
                )["result"]

            # Mutating actions MUST be blocked
            for tool_name, args in [
                ("compile_notebooklm_packet", {"keys": ["ABCD1234"]}),
                ("delta_notebooklm_packet", {"notebook_url_or_id": "nb1"}),
                ("delta_notebooklm_packet", {"notebook_url_or_id": "nb1", "compile_if_changes": False, "mark_synced": True}),
                ("manage_notebooklm_ledger", {"action": "link", "notebook_url": "nb1"}),
                ("manage_notebooklm_ledger", {"action": "mark_synced", "notebook_url": "nb1", "keys": ["ABCD1234"]}),
                ("check_notebooklm_inbox", {"action": "add", "title": "T"}),
                ("check_notebooklm_inbox", {"action": "resolve", "item_id": "id1"}),
            ]:
                res = call(tool_name, args)
                self.assertTrue(res["isError"], f"Expected isError=True for {tool_name} {args}")
                self.assertIn("APORIA_MCP_ALLOW_WRITES=0", res["content"][0]["text"])

            # Read-only actions MUST still succeed
            for tool_name, args in [
                ("manage_notebooklm_ledger", {"action": "list"}),
                ("manage_notebooklm_ledger", {"action": "item_status", "key": "ABCD1234"}),
                ("check_notebooklm_inbox", {"action": "list"}),
                ("check_notebooklm_inbox", {}),
                ("delta_notebooklm_packet", {"notebook_url_or_id": "nb1", "compile_if_changes": False, "mark_synced": False}),
            ]:
                res = call(tool_name, args)
                self.assertFalse(res["isError"], f"Expected read-only {tool_name} {args} to succeed: {res}")

    def test_w2_fa_07_markdown_to_zotero_html_xss_stripping(self) -> None:
        xss_inputs = [
            "<p>Safe</p><script>alert(1)</script>",
            "<p><img/onerror=alert(1) src=x>Hello</p>",
            "<svg/onload=alert(2)>payload</svg><p>Ok</p>",
            '<p><a href="javascript:alert(1)">bad</a></p>',
            '<p><a href="&#x6a;avascript:alert(1)">bad2</a></p>',
            '<p><a href="java&#x09;script:alert(1)">bad3</a></p>',
            '<p><a href="vbscript:msgbox(1)">bad4</a></p>',
            '<p><a href="data:text/html,<script>alert(1)</script>">bad5</a></p>',
            '<iframe src="https://evil.example">x</iframe><style>body{display:none}</style><math><mi>m</mi></math><p onclick="alert(1)">Clean</p>',
        ]
        for raw in xss_inputs:
            out = markdown_to_zotero_html(raw)
            low = out.lower()
            self.assertNotIn("<script", low, raw)
            self.assertNotIn("<iframe", low, raw)
            self.assertNotIn("<svg", low, raw)
            self.assertNotIn("<math", low, raw)
            self.assertNotIn("<style", low, raw)
            self.assertNotIn("<img", low, raw)
            self.assertNotIn("onerror", low, raw)
            self.assertNotIn("onload", low, raw)
            self.assertNotIn("onclick", low, raw)
            self.assertNotIn("javascript:", low, raw)
            self.assertNotIn("vbscript:", low, raw)
            self.assertNotIn("data:text/html", low, raw)

        safe = (
            '<div data-schema-version="9"><p><strong>Bold</strong> and '
            '<a href="https://example.org/doc">Web</a> '
            '<a href="zotero://select/library/items/ABCD1234">@cite</a> '
            '<a href="obsidian://open?vault=V">Obs</a></p></div>'
        )
        sanitized_safe = markdown_to_zotero_html(safe)
        self.assertIn('data-schema-version="9"', sanitized_safe)
        self.assertIn("<strong>Bold</strong>", sanitized_safe)
        self.assertIn('href="https://example.org/doc"', sanitized_safe)
        self.assertIn('href="zotero://select/library/items/ABCD1234"', sanitized_safe)
        self.assertIn('href="obsidian://open?vault=V"', sanitized_safe)

    # ------------------------------------------------------------- W2-FA-27
    def test_w2_fa_27_validate_zotero_key_blocks_traversal_and_injection(self) -> None:
        self.assertEqual(_validate_zotero_key("ABCD1234"), "ABCD1234")
        self.assertEqual(_validate_zotero_key(" a1B2c3D4 "), "a1B2c3D4")

        bad_keys = [
            "../../local/authorize",
            "ABCD1234?format=raw#",
            "ABCD1234/children",
            "../items",
            "ABCD123",
            "ABCD12345",
            "ABCD_123",
            "ABCD-123",
            "ABCD1234\r\nX-Injected: 1",
            "",
        ]
        for bad in bad_keys:
            with self.assertRaises(ValueError, msg=f"Should reject {bad!r}"):
                _validate_zotero_key(bad)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AporiaConfig.from_env(
                {
                    "XDG_DATA_HOME": str(Path(tmp) / "d"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "c"),
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "APORIA_MCP_ALLOW_WRITES": "1",
                }
            )
            client = ZoteroClient(cfg)
            nlm = NotebookLMService(client, cfg)

            for bad in ("../../local/authorize", "ABCD1234?format=raw#"):
                with self.assertRaises(ValueError):
                    client.get_item({"key": bad})
                with self.assertRaises(ValueError):
                    client.search({"collection": bad})
                with self.assertRaises(ValueError):
                    client.get_notes({"key": bad})
                with self.assertRaises(ValueError):
                    client.get_annotations({"key": bad})
                with self.assertRaises(ValueError):
                    client.get_fulltext({"key": "ABCD1234", "attachment_key": bad})
                with self.assertRaises(ValueError):
                    client.create_note({"content": "x", "parent_key": bad})
                with self.assertRaises(ValueError):
                    client.update_item({"key": bad, "fields": {"title": "x"}})
                with self.assertRaises(ValueError):
                    nlm.compile_item(bad)
                with self.assertRaises(ValueError):
                    nlm.resolve_collection_keys(bad)
                with self.assertRaises(ValueError):
                    nlm.item_sync_status(bad)


if __name__ == "__main__":
    unittest.main()
