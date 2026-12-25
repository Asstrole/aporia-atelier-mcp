"""Tests for Zotero HTTP API client, SQLite offline fallback, and NotebookLM service."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from aporia_atelier_mcp.config import AporiaConfig
from aporia_atelier_mcp.notebooklm_core import NotebookLMService, inject_page_anchors
from aporia_atelier_mcp.zotero_client import ZoteroClient, ZoteroError


class _MockZoteroState:
    def __init__(self) -> None:
        self.created_notes: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {
            "ITEM0001": {
                "key": "ITEM0001",
                "version": 3,
                "data": {
                    "key": "ITEM0001",
                    "itemType": "journalArticle",
                    "title": "Authenticity and Archival Evidence",
                    "creators": [{"firstName": "A.", "lastName": "Vega"}],
                    "date": "2024",
                    "DOI": "10.1000/test.1",
                    "abstractNote": "Examines how provenance records shape interpretive trust.",
                    "collections": ["COLL0001"],
                },
                "meta": {"parsedDate": "2024-05-01", "numChildren": 2},
                "bib": "<div>Vega, A. (2024). Authenticity and archival evidence.</div>",
                "citation": "<span>(Vega, 2024)</span>",
            }
        }
        self.attachments = {
            "ATTC0001": {
                "key": "ATTC0001",
                "version": 1,
                "data": {
                    "key": "ATTC0001",
                    "parentItem": "ITEM0001",
                    "itemType": "attachment",
                    "title": "PDF",
                    "contentType": "application/pdf",
                    "linkMode": "imported_file",
                },
            }
        }
        self.annotations = [
            {
                "key": "ANN00001",
                "data": {
                    "annotationType": "highlight",
                    "annotationPageLabel": "14",
                    "annotationColor": "#ffd400",
                    "annotationText": "Provenance records function as interpretive anchors.",
                    "annotationComment": "Key definition",
                    "annotationSortIndex": "00014|00001|00001",
                    "tags": [{"tag": "core"}],
                },
            }
        ]
        self.notes = [
            {
                "key": "NOTE0001",
                "data": {
                    "itemType": "note",
                    "note": "<p>Compare with @vega2024 methodology notes.</p>",
                    "tags": [{"tag": "reading"}],
                    "dateModified": "2026-01-01T00:00:00Z",
                },
            }
        ]
        self.fulltext = "Page one claim.\fPage two evidence."


def _start_mock_zotero(state: _MockZoteroState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _json(self, code: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Zotero-Server-ID", "mock-server-1")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            p = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)
            if p == "/api/":
                self._json(200, {"ok": True})
                return
            if p == "/antigravity/selection":
                self._json(200, {"items": ["ITEM0001"], "collection": "COLL0001"})
                return
            if p in ("/api/users/0/items", "/api/users/0/items/top", "/api/users/0/collections/COLL0001/items/top"):
                self._json(200, list(state.items.values()), {"Total-Results": str(len(state.items))})
                return
            if p == "/api/users/0/items/ITEM0001":
                self._json(200, state.items["ITEM0001"])
                return
            if p == "/api/users/0/items/ITEM0001/children":
                itype = (qs.get("itemType") or [""])[0]
                if itype == "attachment":
                    self._json(200, list(state.attachments.values()))
                elif itype == "note":
                    self._json(200, state.notes)
                else:
                    self._json(200, list(state.attachments.values()) + state.notes)
                return
            if p == "/api/users/0/items/ATTC0001":
                self._json(200, state.attachments["ATTC0001"])
                return
            if p == "/api/users/0/items/ATTC0001/children":
                self._json(200, state.annotations)
                return
            if p == "/api/users/0/items/ATTC0001/fulltext":
                self._json(200, {"content": state.fulltext})
                return
            if p == "/api/users/0/items/ATTC0001/file/view/url":
                self._json(404, {"error": "none"})
                return
            if p == "/api/users/0/collections":
                self._json(200, [{"key": "COLL0001", "data": {"name": "Core Sources", "parentCollection": False}, "meta": {"numItems": 1}}])
                return
            self._json(404, {"error": p})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path == "/better-bibtex/json-rpc":
                method = body.get("method")
                if method == "item.citationkey":
                    self._json(200, {"jsonrpc": "2.0", "id": 1, "result": {"ITEM0001": "vega2024"}})
                    return
                if method == "item.search":
                    want = (body.get("params") or [""])[0]
                    if want == "vega2024":
                        self._json(
                            200,
                            {
                                "jsonrpc": "2.0",
                                "id": 1,
                                "result": [{"id": "http://zotero.org/users/0/items/ITEM0001", "citekey": "vega2024"}],
                            },
                        )
                    else:
                        self._json(200, {"jsonrpc": "2.0", "id": 1, "result": []})
                    return
            if self.path == "/api/users/0/items":
                state.created_notes.extend(body if isinstance(body, list) else [body])
                self._json(200, {"successful": {"0": {"key": "NEWNOTE1"}}, "failed": {}})
                return
            self._json(404, {"error": self.path})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_port}"


def _create_mock_sqlite(zdata_dir: Path) -> None:
    db = zdata_dir / "zotero.sqlite"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
        CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INTEGER, key TEXT);
        CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY);
        CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE itemData (itemID INTEGER, fieldID INTEGER, valueID INTEGER);
        CREATE TABLE collections (collectionID INTEGER PRIMARY KEY, key TEXT, collectionName TEXT, parentCollectionID INTEGER);
        INSERT INTO itemTypes VALUES (1, 'journalArticle'), (2, 'note');
        INSERT INTO items VALUES (1, 1, 'SQLITEM1'), (2, 2, 'SQLNOTE1');
        INSERT INTO fields VALUES (1, 'title'), (2, 'date'), (3, 'DOI');
        INSERT INTO itemDataValues VALUES (10, 'Offline Archive Study'), (11, '2023-04-12'), (12, '10.1000/offline.1');
        INSERT INTO itemData VALUES (1, 1, 10), (1, 2, 11), (1, 3, 12);
        INSERT INTO collections VALUES (1, 'ROOTCOL1', 'Dissertation', NULL), (2, 'SUBCOL02', 'Methods', 1);
        """
    )
    conn.commit()
    conn.close()


class ZoteroAndNotebookLMTests(unittest.TestCase):
    def test_http_client_and_notebooklm_end_to_end(self) -> None:
        state = _MockZoteroState()
        srv, base_url = _start_mock_zotero(state)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = AporiaConfig.from_env(
                    {
                        "ZOTERO_BASE_URL": base_url,
                        "ZOTERO_LOCAL_API_KEY": "test-local-key",
                        "XDG_DATA_HOME": str(Path(tmp) / "data"),
                        "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                        "APORIA_MCP_ALLOW_WRITES": "1",
                    }
                )
                client = ZoteroClient(cfg)
                nlm = NotebookLMService(client, cfg)

                res = client.search({"query": "Authenticity"})
                self.assertEqual(res["source"], "http-api")
                self.assertEqual(res["results"][0]["citekey"], "vega2024")

                item = client.get_item({"key": "ITEM0001"})
                self.assertEqual(item["citekey"], "vega2024")
                self.assertEqual(len(item["attachments"]), 1)

                anns = client.get_annotations({"key": "ITEM0001"})
                self.assertEqual(anns["count"], 1)
                self.assertEqual(anns["annotations"][0]["page"], "14")

                pkt = nlm.compile_packet(keys=["ITEM0001"], return_markdown=True, copy_pdfs=False)
                self.assertEqual(pkt["item_count"], 1)
                self.assertIn("[p. 14 | @vega2024]", pkt["combined_markdown"])
                self.assertIn("[p. 1 | @vega2024]", pkt["combined_markdown"])
                self.assertIn("[p. 2 | @vega2024]", pkt["combined_markdown"])

                # Delta -> new -> mark_synced -> unchanged -> mutate -> updated
                nb_url = "https://notebooklm.google.com/notebook/nb_test_01"
                d1 = nlm.compute_delta(notebook_url_or_id=nb_url, keys=["ITEM0001"], mark_synced=True, copy_pdfs=False)
                self.assertEqual(d1["new_keys"], ["ITEM0001"])
                d2 = nlm.compute_delta(notebook_url_or_id=nb_url, keys=["ITEM0001"], copy_pdfs=False)
                self.assertEqual(d2["unchanged_keys"], ["ITEM0001"])
                self.assertIsNone(d2["packet"])
                state.annotations.append(
                    {
                        "key": "ANN00002",
                        "data": {"annotationType": "highlight", "annotationPageLabel": "22", "annotationText": "New finding"},
                    }
                )
                d3 = nlm.compute_delta(notebook_url_or_id=nb_url, keys=["ITEM0001"], copy_pdfs=False)
                self.assertEqual(d3["updated_keys"], ["ITEM0001"])

                # Ledger link & status
                nlm.link_notebook(notebook_url=nb_url, title="Core Study", collection="COLL0001")
                status = nlm.item_sync_status("ITEM0001")
                self.assertEqual(status["synced_notebooks"][0]["notebook_id"], "nb_test_01")

                # Prompt templates
                pr = nlm.build_prompt(template_id="contradictions", keys=["ITEM0001"], custom_topic="provenance")
                self.assertIn("@vega2024", pr["prompt"])
                self.assertIn("contradictions", pr["prompt"].lower())

                # Inbox add/list/resolve
                entry = nlm.add_to_inbox(title="Verify @vega2024 p. 14", keys=["ITEM0001"])
                self.assertEqual(len(nlm.list_inbox("pending")), 1)
                resolved = nlm.resolve_inbox_item(entry["id"], "Verified verbatim.")
                self.assertEqual(resolved["status"], "resolved")
                self.assertEqual(len(nlm.list_inbox("pending")), 0)

                # Save synthesis with clickable zotero://select link
                saved = nlm.save_synthesis_to_zotero(
                    content="Synthesis citing @vega2024 and @unknown2099.",
                    title="Weekly Synthesis",
                    notebook_url=nb_url,
                )
                self.assertEqual(saved["result"]["created_or_updated"]["0"], "NEWNOTE1")
                self.assertEqual(len(saved["linked_citations"]), 1)
                note_html = state.created_notes[0]["note"]
                self.assertIn('href="zotero://select/library/items/ITEM0001"', note_html)
                self.assertIn("@unknown2099", note_html)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_sqlite_offline_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            zdata = Path(tmp) / "zotero"
            zdata.mkdir()
            _create_mock_sqlite(zdata)

            # Unused loopback port to guarantee HTTP fails and triggers SQLite RO fallback
            cfg = AporiaConfig.from_env(
                {
                    "ZOTERO_BASE_URL": "http://127.0.0.1:9",
                    "ZOTERO_TIMEOUT": "1",
                    "ZOTERO_DATA_DIR": str(zdata),
                    "XDG_DATA_HOME": str(Path(tmp) / "data"),
                    "XDG_CONFIG_HOME": str(Path(tmp) / "cfg"),
                    "APORIA_MCP_ALLOW_WRITES": "0",
                }
            )
            client = ZoteroClient(cfg)
            res = client.search({"query": "offline"})
            self.assertEqual(res["source"], "sqlite-offline")
            self.assertEqual(res["total"], 1)
            self.assertEqual(res["results"][0]["key"], "SQLITEM1")

            cols = client.list_collections({"filter": "methods"})
            self.assertEqual(len(cols), 1)
            self.assertEqual(cols[0]["path"], "Dissertation / Methods")
            self.assertEqual(cols[0]["source"], "sqlite-offline")

            with self.assertRaises(ZoteroError):
                client.search({"collection": "ROOTCOL1"})

    def test_inject_page_anchors(self) -> None:
        self.assertEqual(inject_page_anchors("", "@a"), "")
        self.assertEqual(inject_page_anchors("Single body", "@a"), "[Source Text | @a]\nSingle body")
        self.assertEqual(
            inject_page_anchors("P1\f \fP3", "@a"),
            "[p. 1 | @a]\nP1\n\n[p. 3 | @a]\nP3",
        )


if __name__ == "__main__":
    unittest.main()
