"""Opt-in loopback-locked HTTP bridge server with scoped CORS and optional Bearer token."""
from __future__ import annotations

import hmac
import json
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import SERVER_NAME, __version__
from .config import AporiaConfig, is_loopback_host, validate_bind_host
from .mcp_server import AporiaMCPServer
from .zotero_client import ZoteroError


def _is_valid_host_header(raw_host: str | None, allow_non_loopback: bool) -> bool:
    """Validate HTTP Host header against loopback addresses to block DNS rebinding."""
    if allow_non_loopback:
        return True
    h = (raw_host or "").strip()
    if not h or any(c in h for c in ("/", "\\", "@", " ", "\t", "\r", "\n")):
        return False
    if h.startswith("["):
        m = re.fullmatch(r"\[([0-9A-Fa-f:]+)\](?::(\d{1,5}))?", h)
        if not m:
            return False
        hostname, port_s = m.group(1), m.group(2)
        if port_s is not None and not (1 <= int(port_s) <= 65535):
            return False
        return is_loopback_host(hostname)
    if h.count(":") > 1:
        return is_loopback_host(h)
    if ":" in h:
        hostname, port_s = h.rsplit(":", 1)
        if not port_s.isdigit() or not (1 <= int(port_s) <= 65535):
            return False
    else:
        hostname = h
    return is_loopback_host(hostname)


_EXT_ORIGIN_RE = re.compile(r"^(?:moz-extension|chrome-extension)://[A-Za-z0-9_-]{8,64}$", re.IGNORECASE)


def _is_extension_origin(raw_origin: str | None) -> bool:
    """Return True if raw_origin is a well-formed Firefox or Chromium extension origin."""
    if not raw_origin:
        return False
    return bool(_EXT_ORIGIN_RE.fullmatch(raw_origin.strip()))


def _is_allowed_origin(
    raw_origin: str | None,
    cors_origin: str,
    *,
    allow_extension_origin: bool = False,
) -> bool:
    """Allow absent Origin, Obsidian/Capacitor app origins, exact cors_origin, or token-gated WebExtension origins."""
    if raw_origin is None:
        return True
    origin = raw_origin.strip()
    if not origin or origin.lower() == "null":
        return False
    if cors_origin and cors_origin != "*" and origin.rstrip("/").lower() == cors_origin.rstrip("/").lower():
        return True
    low = origin.lower()
    if low in {"app://obsidian.md", "capacitor://localhost"}:
        return True
    if allow_extension_origin and _is_extension_origin(origin):
        return True
    return False


def create_http_server(
    config: AporiaConfig,
    server: AporiaMCPServer | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer locked to loopback unless explicitly overridden."""
    host = validate_bind_host(config.mcp_host, config.allow_non_loopback)
    mcp = server or AporiaMCPServer(config)

    class BridgeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _has_valid_bearer_token(self) -> bool:
            if not config.http_token:
                return False
            hdr = (self.headers.get("Authorization") or "").strip()
            return hmac.compare_digest(hdr, f"Bearer {config.http_token}")

        def _send_cors(self) -> None:
            raw_origin = (self.headers.get("Origin") or "").strip()
            if bool(config.http_token) and _is_extension_origin(raw_origin):
                self.send_header("Access-Control-Allow-Origin", raw_origin)
                self.send_header("Vary", "Origin")
            else:
                self.send_header("Access-Control-Allow-Origin", config.cors_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Access-Control-Max-Age", "86400")

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.settimeout(30.0)
            except OSError:
                pass

        def _send_json(self, status: int, payload: Any) -> None:
            if status < 400:
                try:
                    payload, _ = mcp.suite._irb.scrub_value(payload)
                except ValueError as irb_err:
                    status = 400
                    payload = {"error": str(irb_err)}
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if status >= 400:
                self.close_connection = True
            self.send_response(status)
            self._send_cors()
            if status >= 400:
                self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_host_and_origin(self, *, is_preflight: bool = False) -> bool:
            if not _is_valid_host_header(self.headers.get("Host"), config.allow_non_loopback):
                self._send_json(403, {"error": "Forbidden: invalid Host header (loopback required)."})
                return False
            allow_ext = bool(config.http_token) if is_preflight else self._has_valid_bearer_token()
            if not _is_allowed_origin(
                self.headers.get("Origin"),
                config.cors_origin,
                allow_extension_origin=allow_ext,
            ):
                self._send_json(403, {"error": "Forbidden: unexpected Origin header."})
                return False
            return True

        def _check_json_content_type(self) -> bool:
            ct = (self.headers.get("Content-Type") or "").strip()
            media_type = ct.split(";", 1)[0].strip().lower()
            if media_type != "application/json":
                self._send_json(415, {"error": "Unsupported Media Type: Content-Type must be application/json."})
                return False
            return True

        def _require_writes(self) -> bool:
            if not config.allow_writes:
                self._send_json(403, {"error": "Write operations are disabled (APORIA_MCP_ALLOW_WRITES=0)."})
                return False
            if not config.http_token:
                self._send_json(403, {"error": "HTTP write endpoints require APORIA_HTTP_TOKEN to be configured."})
                return False
            return True

        def _check_auth(self) -> bool:
            if not config.http_token:
                return True
            hdr = (self.headers.get("Authorization") or "").strip()
            expected = f"Bearer {config.http_token}"
            if hmac.compare_digest(hdr, expected):
                return True
            self._send_json(401, {"error": "Unauthorized: missing or invalid bearer token."})
            return False

        def _read_body(self) -> dict[str, Any]:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Transfer-Encoding is not supported; send an explicit Content-Length header.")
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length < 0:
                raise ValueError("Content-Length must be non-negative.")
            if length == 0:
                return {}
            if length > 10 * 1024 * 1024:
                raise ValueError("Request body exceeds 10 MB limit.")
            raw = self.rfile.read(length)
            if not raw.strip():
                return {}
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {"value": data}

        def do_OPTIONS(self) -> None:  # noqa: N802
            if not self._check_host_and_origin(is_preflight=True):
                return
            self.send_response(204)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host_and_origin():
                return
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            q1 = lambda k, d=None: (qs.get(k) or [d])[0]  # noqa: E731
            try:
                if parsed.path in ("/", "/api/status"):
                    z_ok, total_items, z_err = False, 0, None
                    try:
                        _, hdrs = mcp.zotero.api_get("items", {"limit": 1})
                        z_ok = True
                        total_items = int(hdrs.get("total-results", 0))
                    except ZoteroError as err:
                        z_err = str(err)
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "service": SERVER_NAME,
                            "version": __version__,
                            "host": host,
                            "port": self.server.server_port,
                            "zotero_running": z_ok,
                            "zotero_error": z_err,
                            "total_items": total_items,
                            "suite": mcp.suite.inspect_suite_health() if z_ok or mcp.suite._vault_root() else {"zotero_loopback_online": False, "vault_configured": False, "plugins": []},
                            "ledger_notebooks": len(mcp.nlm.get_ledger().get("notebooks", {})),
                            "pending_inbox": len(mcp.nlm.list_inbox("pending")),
                        },
                    )
                    return
                if parsed.path == "/api/suite/health":
                    self._send_json(200, mcp.suite.inspect_suite_health())
                    return
                if parsed.path == "/api/suite/palette":
                    self._send_json(200, mcp.suite.read_taxonomy_palette())
                    return
                if parsed.path == "/api/suite/objectives":
                    self._send_json(200, mcp.suite.list_research_objectives())
                    return
                if parsed.path == "/api/suite/segments":
                    self._send_json(
                        200,
                        mcp.suite.query_coded_segments(
                            code=q1("code"),
                            query=q1("q") or q1("query"),
                            limit=int(q1("limit", "50")),
                        ),
                    )
                    return
                if parsed.path == "/api/suite/memos":
                    self._send_json(
                        200,
                        mcp.suite.list_analytical_memos(
                            code=q1("code"),
                            query=q1("q") or q1("query"),
                            limit=int(q1("limit", "50")),
                        ),
                    )
                    return
                if parsed.path == "/api/selection":
                    self._send_json(200, mcp.nlm.get_zotero_selection())
                    return
                if parsed.path == "/api/search":
                    self._send_json(
                        200,
                        mcp.zotero.search(
                            {
                                "query": q1("q") or q1("query"),
                                "collection": q1("collection"),
                                "tag": q1("tag"),
                                "fulltext": q1("fulltext") in ("1", "true", "yes"),
                                "limit": int(q1("limit", "25")),
                                "start": int(q1("start", "0")),
                            }
                        ),
                    )
                    return
                if parsed.path == "/api/collections":
                    self._send_json(200, {"collections": mcp.zotero.list_collections({"filter": q1("filter")})})
                    return
                if parsed.path == "/api/item-status":
                    key = q1("key")
                    if not key:
                        self._send_json(400, {"error": "Missing 'key' query parameter."})
                        return
                    self._send_json(200, mcp.nlm.item_sync_status(key))
                    return
                if parsed.path == "/api/ledger":
                    self._send_json(200, mcp.nlm.get_ledger())
                    return
                if parsed.path == "/api/inbox":
                    self._send_json(200, {"items": mcp.nlm.list_inbox(status=q1("status", "pending"))})
                    return
                self._send_json(404, {"error": f"Unknown endpoint: {parsed.path}"})
            except (ZoteroError, ValueError) as err:
                self._send_json(400, {"error": str(err)})
            except Exception as err:  # noqa: BLE001
                self._send_json(500, {"error": f"{type(err).__name__}: {err}"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host_and_origin():
                return
            if not self._check_auth():
                return
            if not self._check_json_content_type():
                return
            parsed = urllib.parse.urlparse(self.path)
            try:
                body = self._read_body()
                if parsed.path == "/api/compile":
                    if not self._require_writes():
                        return
                    res = mcp.nlm.compile_packet(
                        keys=body.get("keys"),
                        collection=body.get("collection"),
                        query=body.get("query"),
                        tag=body.get("tag"),
                        bundle_mode=body.get("bundle_mode") or "merged",
                        max_words_per_bundle=int(body.get("max_words_per_bundle") or 350000),
                        copy_pdfs=bool(body.get("copy_pdfs", True)),
                        stage_dir=body.get("stage_dir"),
                        include_fulltext=bool(body.get("include_fulltext", True)),
                        include_annotations=bool(body.get("include_annotations", True)),
                        include_notes=bool(body.get("include_notes", True)),
                        return_markdown=bool(body.get("return_markdown", True)),
                        packet_name=body.get("packet_name"),
                    )
                    self._send_json(200, res)
                    return
                if parsed.path == "/api/delta":
                    compile_if_changes = bool(body.get("compile_if_changes", True))
                    mark_synced = bool(body.get("mark_synced", False))
                    if (compile_if_changes or mark_synced) and not self._require_writes():
                        return
                    self._send_json(
                        200,
                        mcp.nlm.compute_delta(
                            notebook_url_or_id=body.get("notebook_url") or body.get("notebook_id") or "",
                            collection=body.get("collection"),
                            keys=body.get("keys"),
                            compile_if_changes=compile_if_changes,
                            mark_synced=mark_synced,
                            return_markdown=bool(body.get("return_markdown", True)),
                        ),
                    )
                    return
                if parsed.path == "/api/prompt":
                    self._send_json(
                        200,
                        mcp.nlm.build_prompt(
                            template_id=body.get("template_id") or "synthesis_matrix",
                            keys=body.get("keys"),
                            collection=body.get("collection"),
                            custom_topic=body.get("custom_topic"),
                        ),
                    )
                    return
                if parsed.path == "/api/resolve-citekeys":
                    src = body.get("citekeys") if body.get("citekeys") is not None else body.get("text", "")
                    self._send_json(200, {"resolved": mcp.nlm.resolve_citekeys(src)})
                    return
                if parsed.path == "/api/save-synthesis":
                    if not self._require_writes():
                        return
                    self._send_json(
                        200,
                        mcp.nlm.save_synthesis_to_zotero(
                            content=body.get("content", ""),
                            title=body.get("title"),
                            notebook_url=body.get("notebook_url"),
                            parent_key=body.get("parent_key"),
                            collection=body.get("collection"),
                            auto_link_cited=bool(body.get("auto_link_cited", True)),
                            extra_tags=body.get("extra_tags"),
                        ),
                    )
                    return
                if parsed.path == "/api/ledger":
                    act = str(body.get("action") or "link").strip().lower()
                    if act == "list":
                        self._send_json(200, mcp.nlm.get_ledger())
                        return
                    if act in ("item_status", "status"):
                        key = body.get("key")
                        if not key:
                            self._send_json(400, {"error": "Missing 'key' field."})
                            return
                        self._send_json(200, mcp.nlm.item_sync_status(str(key)))
                        return
                    if not self._require_writes():
                        return
                    if act not in ("link", "mark_synced"):
                        self._send_json(400, {"error": f"Unknown ledger action: {act}"})
                        return
                    nb = mcp.nlm.link_notebook(
                        notebook_url=body.get("notebook_url") or body.get("notebook_id") or "",
                        title=body.get("title"),
                        collection=body.get("collection"),
                        keys=body.get("keys"),
                        mark_synced=(act == "mark_synced") or bool(body.get("mark_synced")),
                    )
                    self._send_json(200, {"notebook": nb})
                    return
                if parsed.path == "/api/inbox":
                    act = str(body.get("action") or "").strip().lower()
                    if act in ("list", "status", "summary"):
                        self._send_json(200, {"items": mcp.nlm.list_inbox(status=body.get("status") or "pending")})
                        return
                    if not self._require_writes():
                        return
                    if act == "resolve" or body.get("item_id"):
                        self._send_json(200, {"item": mcp.nlm.resolve_inbox_item(body["item_id"], body.get("resolution_note"))})
                    else:
                        self._send_json(
                            200,
                            {
                                "item": mcp.nlm.add_to_inbox(
                                    title=body.get("title") or "Research Task",
                                    content=body.get("content") or "",
                                    kind=body.get("kind") or "verify_synthesis",
                                    notebook_url=body.get("notebook_url"),
                                    keys=body.get("keys"),
                                    collection=body.get("collection"),
                                )
                            },
                        )
                    return
                self._send_json(404, {"error": f"Unknown endpoint: {parsed.path}"})
            except (ZoteroError, ValueError, KeyError, json.JSONDecodeError) as err:
                self._send_json(400, {"error": str(err)})
            except Exception as err:  # noqa: BLE001
                self._send_json(500, {"error": f"{type(err).__name__}: {err}"})

    ThreadingHTTPServer.allow_reuse_address = True
    return ThreadingHTTPServer((host, config.mcp_port), BridgeHandler)
