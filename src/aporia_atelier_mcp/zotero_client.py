"""Zotero local HTTP API client with Better BibTeX JSON-RPC & offline SQLite RO fallback."""
from __future__ import annotations

import html
from html.parser import HTMLParser
import json
import os
import re
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .config import AporiaConfig, is_loopback_host

APP_NAME = "Aporia Atelier MCP"


class ZoteroError(Exception):
    """Raised when Zotero API requests fail or writes are disabled."""


def strip_html(text: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", text or "")
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def creators_str(creators: list[dict[str, Any]], max_names: int = 3) -> str:
    names = [c.get("lastName") or c.get("name") or c.get("firstName") or "?" for c in (creators or [])]
    if len(names) > max_names:
        return ", ".join(names[:max_names]) + " et al."
    return ", ".join(names)


def year_of(data: dict[str, Any], meta: dict[str, Any] | None = None) -> str:
    parsed = (meta or {}).get("parsedDate", "")
    if parsed:
        return parsed[:4]
    found = re.findall(r"\d{4}", data.get("date", "") or "")
    return found[0] if found else ""


def clamp(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(val)))
    except (TypeError, ValueError):
        return default


_ZOTERO_KEY_RE = re.compile(r"[A-Za-z0-9]{8}")
_SAFE_HTML_TAGS = frozenset(
    {
        "p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
        "ul", "ol", "li", "br", "strong", "b", "em", "i", "u", "s",
        "code", "pre", "blockquote", "hr",
        "table", "thead", "tbody", "tr", "th", "td",
        "span", "mark", "a",
    }
)
_VOID_HTML_TAGS = frozenset({"br", "hr"})
_DROP_CONTENT_TAGS = frozenset(
    {"script", "style", "iframe", "svg", "math", "object", "embed", "noscript", "template"}
)
_SAFE_GLOBAL_ATTRS = frozenset(
    {
        "class", "title",
        "data-schema-version", "data-taxonomy", "data-tnt-slot",
        "data-tnt-subcode", "data-tnt-sync-zone",
    }
)
_SAFE_CELL_ATTRS = frozenset({"colspan", "rowspan"})
_SAFE_HREF_RE = re.compile(r"^(?:https?://|zotero://|obsidian://)", re.IGNORECASE)
_HTML_DETECT_RE = re.compile(
    r"(?i)</?(?:p|div|h[1-6]|ul|ol|li|br|strong|b|em|i|u|s|code|pre|blockquote|hr|"
    r"table|thead|tbody|tr|th|td|span|mark|a|script|style|iframe|svg|math|img|object|embed|form)\b"
)


def _validate_zotero_key(raw: Any, label: str = "key") -> str:
    """Validate an 8-character alphanumeric Zotero item, attachment, or collection key."""
    if not isinstance(raw, str):
        raise ValueError(f"Invalid Zotero {label}: expected an 8-character alphanumeric string.")
    cleaned = raw.strip()
    if not _ZOTERO_KEY_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid Zotero {label}: {raw!r} (expected 8 alphanumeric characters).")
    return cleaned


def _sanitize_href(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = html.unescape(str(raw)).strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    if not _SAFE_HREF_RE.match(cleaned):
        return None
    return cleaned


class _ZoteroHTMLSanitizer(HTMLParser):
    """Strict allowlist HTML sanitizer for Zotero note payloads."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._skip_depth = 0
        self._open_tags: list[str] = []

    def _emit_start(self, tag: str, attrs: list[tuple[str, str | None]], self_closing: bool) -> None:
        t = (tag or "").lower()
        if t in _DROP_CONTENT_TAGS:
            if not self_closing:
                self._skip_depth += 1
            return
        if self._skip_depth > 0 or t not in _SAFE_HTML_TAGS:
            return
        safe_attrs: list[str] = []
        for k, v in attrs:
            kl = (k or "").lower().strip()
            if not kl or kl.startswith("on"):
                continue
            val = "" if v is None else str(v)
            if t == "a" and kl == "href":
                href = _sanitize_href(val)
                if href:
                    safe_attrs.append(f' href="{html.escape(href, quote=True)}"')
            elif t in ("td", "th") and kl in _SAFE_CELL_ATTRS:
                if val.strip().isdigit():
                    safe_attrs.append(f' {kl}="{val.strip()}"')
            elif kl in _SAFE_GLOBAL_ATTRS:
                if any(ord(ch) < 32 or ord(ch) == 127 for ch in val):
                    continue
                safe_attrs.append(f' {kl}="{html.escape(val, quote=True)}"')
        attr_str = "".join(safe_attrs)
        if t in _VOID_HTML_TAGS:
            self._out.append(f"<{t}{attr_str}>")
        elif self_closing:
            self._out.append(f"<{t}{attr_str}></{t}>")
        else:
            self._out.append(f"<{t}{attr_str}>")
            self._open_tags.append(t)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._emit_start(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._emit_start(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        t = (tag or "").lower()
        if t in _DROP_CONTENT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if self._skip_depth > 0 or t not in _SAFE_HTML_TAGS or t in _VOID_HTML_TAGS:
            return
        if t in self._open_tags:
            while self._open_tags:
                top = self._open_tags.pop()
                self._out.append(f"</{top}>")
                if top == t:
                    break

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._out.append(html.escape(data, quote=False))

    def get_html(self) -> str:
        while self._open_tags:
            self._out.append(f"</{self._open_tags.pop()}>")
        return "".join(self._out)


def sanitize_zotero_html(raw_html: str) -> str:
    """Sanitize raw HTML using a strict tag/attribute/href allowlist."""
    parser = _ZoteroHTMLSanitizer()
    parser.feed(raw_html or "")
    parser.close()
    return parser.get_html()


def markdown_to_zotero_html(text: str) -> str:
    if _HTML_DETECT_RE.search(text or ""):
        return sanitize_zotero_html(text or "")
    out: list[str] = []
    in_list = False
    for line in (text or "").splitlines():
        esc = html.escape(line)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", esc)
        hdr = re.match(r"^(#{1,6})\s+(.*)", esc)
        li = re.match(r"^\s*[-*]\s+(.*)", line)
        if li:
            if not in_list:
                out.append("<ul>")
                in_list = True
            item_body = re.sub(r"^\s*[-*]\s+", "", esc)
            out.append(f"<li>{item_body}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if hdr:
            lvl = len(hdr.group(1))
            out.append(f"<h{lvl}>{hdr.group(2)}</h{lvl}>")
        elif esc.strip():
            out.append(f"<p>{esc}</p>")
    if in_list:
        out.append("</ul>")
    return '<div data-schema-version="9">' + "".join(out) + "</div>"


_LOOPBACK_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ZoteroClient:
    """Stdlib-only client for Zotero Local API v3, Better BibTeX, and read-only SQLite."""

    def __init__(self, config: AporiaConfig) -> None:
        self.config = config
        self.base = config.zotero_base_url.rstrip("/")
        self.api = f"{self.base}/api"
        self.lib = config.zotero_library.strip("/")
        self.bbt_url = f"{self.base}/better-bibtex/json-rpc"
        self._server_id: str | None = None
        self._session_key: str | None = None

    def _require_writes(self) -> None:
        if not self.config.allow_writes:
            raise ZoteroError("Write tools are disabled (APORIA_MCP_ALLOW_WRITES=0).")

    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        data = None
        hdrs = {"Zotero-API-Version": "3"}
        if headers:
            hdrs.update(headers)
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        eff_timeout = self.config.zotero_timeout if timeout is None else timeout
        parsed_host = urllib.parse.urlparse(url).hostname or ""
        opener = _LOOPBACK_OPENER.open if is_loopback_host(parsed_host) else urllib.request.urlopen
        try:
            with opener(req, timeout=eff_timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            try:
                return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()
            finally:
                err.close()
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            reason = getattr(err, "reason", err)
            raise ZoteroError(
                f"Cannot reach Zotero at {self.base} ({reason}). Ensure Zotero is running "
                "with 'Allow other applications on this computer to communicate with Zotero' enabled."
            ) from None

    def api_get(self, path: str, params: dict[str, Any] | None = None, raw: bool = False) -> tuple[Any, dict[str, str]]:
        if ".." in path or "?" in path or "#" in path or any(c in path for c in ("\r", "\n", "\x00")):
            raise ValueError(f"Unsafe Zotero API path: {path!r}")
        q = {k: v for k, v in (params or {}).items() if v not in (None, "", [])}
        url = f"{self.api}/{self.lib}/{path.lstrip('/')}"
        if q:
            url += "?" + urllib.parse.urlencode(q, doseq=True)
        status, hdrs, body = self.request("GET", url)
        if status == 404:
            raise ZoteroError(f"Not found: {path}")
        if status >= 400:
            raise ZoteroError(f"GET {path} -> HTTP {status}: {body[:300].decode(errors='replace')}")
        if raw:
            return body.decode(errors="replace"), hdrs
        return json.loads(body or b"null"), hdrs

    def bbt(self, method: str, *params: Any) -> Any:
        status, _, body = self.request(
            "POST",
            self.bbt_url,
            {"jsonrpc": "2.0", "method": method, "params": list(params), "id": 1},
        )
        if status >= 400:
            raise ZoteroError(f"Better BibTeX {method} -> HTTP {status}")
        res = json.loads(body)
        if "error" in res:
            raise ZoteroError(f"Better BibTeX {method}: {res['error'].get('message')}")
        return res.get("result")

    def citekeys(self, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        try:
            return self.bbt("item.citationkey", keys) or {}
        except ZoteroError:
            return {}

    def server_id(self) -> str:
        if not self._server_id:
            _, hdrs, _ = self.request("GET", f"{self.api}/")
            self._server_id = hdrs.get("zotero-server-id", "")
            if not self._server_id:
                _, hdrs2, _ = self.request("GET", f"{self.api}/{self.lib}/items?limit=1")
                self._server_id = hdrs2.get("zotero-server-id", "")
        return self._server_id

    def load_key(self) -> str | None:
        if self._session_key:
            return self._session_key
        if self.config.zotero_local_api_key:
            return self.config.zotero_local_api_key
        try:
            return self.config.key_file.read_text(encoding="utf-8").strip() or None
        except FileNotFoundError:
            return None

    def authorize(self) -> str:
        self._require_writes()
        status, _, body = self.request(
            "POST",
            f"{self.api}/local/authorize",
            {"appName": APP_NAME},
            headers={"Zotero-Server-ID": self.server_id()},
            timeout=300.0,
        )
        if status >= 400:
            raise ZoteroError(f"Authorization refused or failed (HTTP {status}): {body[:200].decode(errors='replace')}")
        res = json.loads(body)
        key = res.get("key")
        if not key:
            raise ZoteroError(f"Unexpected authorize response: {res}")
        self._session_key = key
        if res.get("remember", True):
            self.config.config_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.config.key_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(key)
        return key

    def api_write(self, method: str, path: str, body: Any = None, version: int | None = None) -> Any:
        self._require_writes()
        if ".." in path or "?" in path or "#" in path or any(c in path for c in ("\r", "\n", "\x00")):
            raise ValueError(f"Unsafe Zotero API path: {path!r}")
        key = self.load_key() or self.authorize()
        hdrs = {"Zotero-API-Key": key, "Zotero-Server-ID": self.server_id()}
        if version is not None:
            hdrs["If-Unmodified-Since-Version"] = str(version)
        url = f"{self.api}/{self.lib}/{path.lstrip('/')}"
        status, _, rb = self.request(method, url, body, hdrs)
        if status in (401, 403) and not self.config.zotero_local_api_key:
            try:
                self.config.key_file.unlink()
            except FileNotFoundError:
                pass
            hdrs["Zotero-API-Key"] = self.authorize()
            status, _, rb = self.request(method, url, body, hdrs)
        if status == 412:
            raise ZoteroError("Item changed since it was read (HTTP 412). Re-read and retry.")
        if status >= 400:
            raise ZoteroError(f"{method} {path} -> HTTP {status}: {rb[:400].decode(errors='replace')}")
        return json.loads(rb) if rb.strip() else {"status": status}

    @staticmethod
    def write_result(res: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {"created_or_updated": {}, "failed": res.get("failed", {})}
        for idx, val in (res.get("successful") or {}).items():
            out["created_or_updated"][idx] = val.get("key") if isinstance(val, dict) else val
        for idx, key in (res.get("success") or {}).items():
            out["created_or_updated"].setdefault(idx, key)
        if res.get("unchanged"):
            out["unchanged"] = res["unchanged"]
        return out

    @staticmethod
    def summarize(item: dict[str, Any], ck: dict[str, str] | None = None) -> dict[str, Any]:
        d, m = item.get("data", {}), item.get("meta", {})
        out: dict[str, Any] = {
            "key": item.get("key"),
            "type": d.get("itemType"),
            "title": d.get("title") or (d.get("note", "")[:80]),
            "creators": creators_str(d.get("creators", [])),
            "year": year_of(d, m),
        }
        if ck and item.get("key") in ck:
            out["citekey"] = ck[item["key"]]
        if d.get("publicationTitle") or d.get("bookTitle"):
            out["in"] = d.get("publicationTitle") or d.get("bookTitle")
        if d.get("DOI"):
            out["doi"] = d["DOI"]
        if m.get("numChildren"):
            out["children"] = m["numChildren"]
        if item.get("citation"):
            out["cite"] = html.unescape(strip_html(item["citation"]))
        return out

    # ---------------------------------------------------- offline SQLite RO
    def _sqlite_path(self) -> Path | None:
        if not self.config.zotero_data_dir:
            return None
        cand = self.config.zotero_data_dir / "zotero.sqlite"
        return cand if cand.is_file() else None

    def _open_sqlite_ro(self) -> sqlite3.Connection:
        db_path = self._sqlite_path()
        if not db_path:
            raise ZoteroError("ZOTERO_DATA_DIR/zotero.sqlite is not available for offline fallback.")
        uri = f"file:{urllib.parse.quote(str(db_path.resolve()))}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _sqlite_search(self, args: dict[str, Any]) -> dict[str, Any]:
        conn = self._open_sqlite_ro()
        try:
            limit = clamp(args.get("limit"), 1, 100, 25)
            start = clamp(args.get("start"), 0, 10**7, 0)
            query = (args.get("query") or "").strip().lower()
            like_pat = f"%{query}%" if query else None
            base_sql = """
                SELECT i.itemID, i.key, it.typeName,
                       MAX(CASE WHEN f.fieldName='title' THEN iv.value END) AS title,
                       MAX(CASE WHEN f.fieldName='date' THEN iv.value END) AS date,
                       MAX(CASE WHEN f.fieldName='DOI' THEN iv.value END) AS doi
                FROM items i
                JOIN itemTypes it ON it.itemTypeID = i.itemTypeID
                LEFT JOIN deletedItems di ON di.itemID = i.itemID
                LEFT JOIN itemData id ON id.itemID = i.itemID
                LEFT JOIN fields f ON f.fieldID = id.fieldID AND f.fieldName IN ('title', 'date', 'DOI')
                LEFT JOIN itemDataValues iv ON iv.valueID = id.valueID
                WHERE di.itemID IS NULL AND it.typeName NOT IN ('attachment', 'note', 'annotation')
                GROUP BY i.itemID
            """
            if like_pat:
                having_sql = """
                    HAVING LOWER(COALESCE(title, '')) LIKE ?
                        OR LOWER(COALESCE(date, '')) LIKE ?
                        OR LOWER(COALESCE(doi, '')) LIKE ?
                """
                params: tuple[Any, ...] = (like_pat, like_pat, like_pat)
                total = conn.execute(f"SELECT COUNT(*) FROM ({base_sql} {having_sql})", params).fetchone()[0]
                rows = conn.execute(
                    f"{base_sql} {having_sql} ORDER BY i.itemID DESC LIMIT ? OFFSET ?",
                    (*params, limit, start),
                ).fetchall()
            else:
                total = conn.execute(f"SELECT COUNT(*) FROM ({base_sql})").fetchone()[0]
                rows = conn.execute(
                    f"{base_sql} ORDER BY i.itemID DESC LIMIT ? OFFSET ?",
                    (limit, start),
                ).fetchall()
            sliced: list[dict[str, Any]] = []
            for r in rows:
                title = r["title"] or ""
                date_val = r["date"] or ""
                doi = r["doi"] or ""
                rec: dict[str, Any] = {
                    "key": r["key"],
                    "type": r["typeName"],
                    "title": title,
                    "year": (re.findall(r"\d{4}", date_val) or [""])[0],
                }
                if doi:
                    rec["doi"] = doi
                sliced.append(rec)
            return {"source": "sqlite-offline", "total": int(total), "start": start, "results": sliced}
        finally:
            conn.close()

    def _sqlite_collections(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        conn = self._open_sqlite_ro()
        try:
            rows = conn.execute(
                "SELECT collectionID, key, collectionName, parentCollectionID FROM collections"
            ).fetchall()
            by_id = {r["collectionID"]: r for r in rows}

            def full_path(row: sqlite3.Row) -> str:
                parts: list[str] = []
                cur: sqlite3.Row | None = row
                seen: set[int] = set()
                while cur is not None and cur["collectionID"] not in seen:
                    seen.add(cur["collectionID"])
                    parts.append(cur["collectionName"])
                    pid = cur["parentCollectionID"]
                    cur = by_id.get(pid) if pid is not None else None
                return " / ".join(reversed(parts))

            flt = (args.get("filter") or "").lower()
            out = []
            for r in rows:
                p = full_path(r)
                if flt and flt not in p.lower():
                    continue
                out.append({"key": r["key"], "path": p, "source": "sqlite-offline"})
            return sorted(out, key=lambda x: x["path"].lower())
        finally:
            conn.close()

    def find_storage_pdf(self, attachment_key: str) -> Path | None:
        if not self.config.zotero_data_dir or not re.fullmatch(r"[A-Z0-9]{8}", attachment_key or ""):
            return None
        folder = self.config.zotero_data_dir / "storage" / attachment_key
        if not folder.is_dir():
            return None
        for child in sorted(folder.iterdir()):
            if child.is_file() and child.suffix.lower() == ".pdf":
                return child
        return None

    # ------------------------------------------------------------------ tools
    def search(self, args: dict[str, Any]) -> dict[str, Any]:
        params = {
            "q": args.get("query"),
            "qmode": "everything" if args.get("fulltext") else "titleCreatorYear",
            "itemType": args.get("item_type") or (None if args.get("fulltext") else "-attachment"),
            "tag": args.get("tag"),
            "limit": clamp(args.get("limit"), 1, 100, 25),
            "start": clamp(args.get("start"), 0, 10**7, 0),
            "sort": args.get("sort") or ("dateAdded" if not args.get("query") else None),
            "direction": args.get("direction") or ("desc" if not args.get("query") else None),
            "include": "data,citation",
            "style": args.get("style") or "apa",
        }
        if args.get("collection"):
            col_key = _validate_zotero_key(args["collection"], "collection")
            path = f"collections/{col_key}/items"
        else:
            path = "items"
        if args.get("top_level_only", True) and not args.get("fulltext"):
            path += "/top"
        try:
            items, hdrs = self.api_get(path, params)
        except ZoteroError:
            if self._sqlite_path() and not args.get("collection") and not args.get("tag"):
                return self._sqlite_search(args)
            raise

        if args.get("fulltext"):
            order: list[str] = []
            parents: dict[str, dict[str, Any]] = {}
            for item in items:
                pk = item["data"].get("parentItem")
                if pk:
                    order.append(pk)
                else:
                    order.append(item["key"])
                    parents[item["key"]] = item
            missing = [k for k in dict.fromkeys(order) if k not in parents]
            for idx in range(0, len(missing), 50):
                chunk = missing[idx:idx + 50]
                got, _ = self.api_get(
                    "items",
                    {"itemKey": ",".join(chunk), "include": "data,citation", "style": params["style"]},
                )
                for g in got:
                    gp = g["data"].get("parentItem")
                    if gp and g["data"]["itemType"] == "attachment":
                        order = [gp if k == g["key"] else k for k in order]
                        if gp not in parents:
                            gp_clean = _validate_zotero_key(gp, "parent_key")
                            p2, _ = self.api_get(f"items/{gp_clean}", {"include": "data,citation", "style": params["style"]})
                            parents[gp] = p2
                    else:
                        parents[g["key"]] = g
            items = [parents[k] for k in dict.fromkeys(order) if k in parents]

        ck = self.citekeys([i["key"] for i in items])
        return {
            "source": "http-api",
            "total": int(hdrs.get("total-results", len(items))),
            "start": params["start"],
            "results": [self.summarize(i, ck) for i in items],
        }

    def get_item(self, args: dict[str, Any]) -> dict[str, Any]:
        key = _validate_zotero_key(args["key"], "key")
        item, _ = self.api_get(f"items/{key}", {"include": "data,citation,bib", "style": args.get("style") or "apa"})
        d = item["data"]
        out = {k: v for k, v in d.items() if v not in ("", [], {}, None) and k not in ("relations", "version")}
        out["citekey"] = self.citekeys([key]).get(key)
        if item.get("bib"):
            out["formatted_reference"] = strip_html(item["bib"])
        if d.get("itemType") not in ("attachment", "note", "annotation"):
            kids, _ = self.api_get(f"items/{key}/children", {"limit": 100})
            out["attachments"] = [
                {
                    "key": k["key"],
                    "title": k["data"].get("title"),
                    "contentType": k["data"].get("contentType"),
                    "linkMode": k["data"].get("linkMode"),
                }
                for k in kids
                if k["data"]["itemType"] == "attachment"
            ]
            out["notes"] = [
                {"key": k["key"], "preview": strip_html(k["data"].get("note", ""))[:200]}
                for k in kids
                if k["data"]["itemType"] == "note"
            ]
        return out

    def attachments_for(self, key: str) -> list[dict[str, Any]]:
        clean_key = _validate_zotero_key(key, "key")
        item, _ = self.api_get(f"items/{clean_key}")
        if item["data"]["itemType"] == "attachment":
            return [item]
        kids, _ = self.api_get(f"items/{clean_key}/children", {"itemType": "attachment", "limit": 100})
        order = {"application/pdf": 0, "application/epub+zip": 1, "text/html": 2}
        return sorted(kids, key=lambda k: order.get(k["data"].get("contentType"), 9))

    def file_path(self, att_key: str) -> str | None:
        clean_att = _validate_zotero_key(att_key, "attachment_key")
        try:
            txt, _ = self.api_get(f"items/{clean_att}/file/view/url", raw=True)
            txt = txt.strip()
            if txt.startswith("file://"):
                return urllib.parse.unquote(urllib.parse.urlparse(txt).path)
        except ZoteroError:
            pass
        fallback = self.find_storage_pdf(clean_att)
        return str(fallback) if fallback else None

    def get_fulltext(self, args: dict[str, Any]) -> dict[str, Any]:
        clean_key = _validate_zotero_key(args["key"], "key")
        want_att = _validate_zotero_key(args["attachment_key"], "attachment_key") if args.get("attachment_key") else None
        atts = self.attachments_for(clean_key)
        if not atts:
            raise ZoteroError("Item has no attachments.")
        if want_att:
            atts = [x for x in atts if x["key"] == want_att] or atts
        text: str | None = None
        src: str | None = None
        used: dict[str, Any] | None = None
        for att in atts:
            att_k = _validate_zotero_key(att["key"], "attachment_key")
            try:
                ft, _ = self.api_get(f"items/{att_k}/fulltext")
                if ft and ft.get("content"):
                    text, src, used = ft["content"], "zotero-index", att
                    break
            except ZoteroError:
                pass
            p = self.file_path(att_k)
            if p and os.path.exists(p):
                ct = att["data"].get("contentType", "")
                if ct == "application/pdf" and shutil.which("pdftotext"):
                    proc = subprocess.run(
                        ["pdftotext", "-layout", "--", p, "-"],
                        capture_output=True,
                        text=True,
                        timeout=120,
                        check=False,
                    )
                    if proc.stdout.strip():
                        text, src, used = proc.stdout, "pdftotext", att
                        break
                elif ct.startswith("text/"):
                    raw = Path(p).read_text(encoding="utf-8", errors="replace")
                    text = strip_html(raw) if "html" in ct else raw
                    src, used = "file", att
                    break
        if not text or not used:
            raise ZoteroError("No full text available (not indexed and no readable file).")
        offset = clamp(args.get("offset"), 0, 10**9, 0)
        maxc = clamp(args.get("max_chars"), 1000, 400000, 60000)
        chunk = text[offset:offset + maxc]
        return {
            "attachment_key": used["key"],
            "attachment_title": used["data"].get("title"),
            "source": src,
            "total_chars": len(text),
            "offset": offset,
            "returned_chars": len(chunk),
            "next_offset": offset + len(chunk) if offset + len(chunk) < len(text) else None,
            "text": chunk,
        }

    def get_annotations(self, args: dict[str, Any]) -> dict[str, Any]:
        clean_key = _validate_zotero_key(args["key"], "key")
        atts = self.attachments_for(clean_key)
        out: list[dict[str, Any]] = []
        for att in atts:
            att_k = _validate_zotero_key(att["key"], "attachment_key")
            kids, _ = self.api_get(f"items/{att_k}/children", {"itemType": "annotation", "limit": 100})
            start = 100
            while len(kids) == start:
                more, _ = self.api_get(
                    f"items/{att_k}/children",
                    {"itemType": "annotation", "limit": 100, "start": start},
                )
                if not more:
                    break
                kids += more
                start += 100
            for k in sorted(kids, key=lambda x: x["data"].get("annotationSortIndex", "")):
                d = k["data"]
                ann: dict[str, Any] = {
                    "key": k["key"],
                    "attachment": att["key"],
                    "type": d.get("annotationType"),
                    "page": d.get("annotationPageLabel"),
                    "color": d.get("annotationColor"),
                }
                if d.get("annotationText"):
                    ann["text"] = d["annotationText"]
                if d.get("annotationComment"):
                    ann["comment"] = d["annotationComment"]
                if d.get("tags"):
                    ann["tags"] = [t["tag"] for t in d["tags"]]
                out.append(ann)
        return {"count": len(out), "annotations": out}

    def get_notes(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        clean_key = _validate_zotero_key(args["key"], "key")
        kids, _ = self.api_get(f"items/{clean_key}/children", {"itemType": "note", "limit": 100})
        return [
            {
                "key": k["key"],
                "tags": [t["tag"] for t in k["data"].get("tags", [])],
                "dateModified": k["data"].get("dateModified"),
                "text": strip_html(k["data"].get("note", "")),
            }
            for k in kids
        ]

    def list_collections(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        cols: list[dict[str, Any]] = []
        start = 0
        try:
            while True:
                page, _ = self.api_get("collections", {"limit": 100, "start": start})
                cols += page
                if len(page) < 100:
                    break
                start += 100
        except ZoteroError:
            if self._sqlite_path():
                return self._sqlite_collections(args)
            raise
        by_key = {c["key"]: c for c in cols}

        def col_path(c: dict[str, Any]) -> str:
            parts: list[str] = []
            cur: dict[str, Any] | None = c
            while cur:
                parts.append(cur["data"]["name"])
                cur = by_key.get(cur["data"].get("parentCollection") or "")
            return " / ".join(reversed(parts))

        res = [{"key": c["key"], "path": col_path(c), "items": c["meta"].get("numItems", 0)} for c in cols]
        if args.get("filter"):
            flt = args["filter"].lower()
            res = [r for r in res if flt in r["path"].lower()]
        return sorted(res, key=lambda r: r["path"].lower())

    def list_tags(self, args: dict[str, Any]) -> list[dict[str, Any]]:
        tags, _ = self.api_get(
            "tags",
            {"q": args.get("filter"), "qmode": "contains", "limit": clamp(args.get("limit"), 1, 1000, 200)},
        )
        return [{"tag": t["tag"], "items": t.get("meta", {}).get("numItems")} for t in tags]

    def format_items(self, args: dict[str, Any]) -> Any:
        keys = [_validate_zotero_key(k, "key") for k in args["keys"]]
        fmt = args.get("format", "bibliography")
        chunks = [keys[i:i + 50] for i in range(0, len(keys), 50)] or [[]]
        if fmt == "citation":
            out_cit: dict[str, str] = {}
            key_set = set(keys)
            for chunk in chunks:
                if not chunk:
                    continue
                params: dict[str, Any] = {
                    "itemKey": ",".join(chunk),
                    "format": "json",
                    "include": "citation",
                    "style": args.get("style") or "apa",
                    "locale": args.get("locale"),
                }
                items, _ = self.api_get("items", params)
                for i in items:
                    if i["key"] in key_set:
                        out_cit[i["key"]] = strip_html(i.get("citation", ""))
            return out_cit
        if fmt not in ("bibtex", "biblatex", "ris", "csljson", "bibliography"):
            raise ZoteroError(f"Unknown format {fmt}")
        parts: list[str] = []
        for chunk in chunks:
            if not chunk:
                continue
            params = {"itemKey": ",".join(chunk)}
            if fmt == "bibliography":
                params.update(format="bib", style=args.get("style") or "apa", locale=args.get("locale"))
            else:
                params["format"] = fmt
            txt, _ = self.api_get("items", params, raw=True)
            parts.append(strip_html(txt) if fmt == "bibliography" else txt)
        return "\n".join(p for p in parts if p)

    def get_by_citekey(self, args: dict[str, Any]) -> dict[str, Any]:
        want = args["citekey"].lstrip("@").strip()
        try:
            res = self.bbt("item.search", want) or []
            for r in res:
                if r.get("citekey") == want or r.get("citation-key") == want:
                    key = r["id"].rstrip("/").split("/")[-1]
                    return self.get_item({"key": key})
        except ZoteroError:
            pass
        # Fallback: native Zotero 8+ citationKey field or Extra: Citation Key: <want>
        items, _ = self.api_get("items", {"q": want, "qmode": "everything", "limit": 40})
        for it in items or []:
            data = it.get("data") or {}
            if data.get("citationKey") == want:
                return self.get_item({"key": it["key"]})
            extra = data.get("extra") or ""
            for ln in extra.splitlines():
                if ln.lower().startswith("citation key:") and ln.split(":", 1)[1].strip() == want:
                    return self.get_item({"key": it["key"]})
        raise ZoteroError(f"No item with citekey {want}")

    def authorize_writes(self, args: dict[str, Any]) -> str:
        self._require_writes()
        if self.load_key() and not args.get("force"):
            return "A local API key is already stored; writes are enabled. Use force=true to re-authorize."
        self.authorize()
        return f"Authorized. Key stored at {self.config.key_file}."

    def create_note(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_writes()
        note: dict[str, Any] = {
            "itemType": "note",
            "note": markdown_to_zotero_html(args["content"]),
            "tags": [{"tag": t} for t in args.get("tags", [])],
        }
        if args.get("parent_key"):
            note["parentItem"] = _validate_zotero_key(args["parent_key"], "parent_key")
        if args.get("collection"):
            note["collections"] = [_validate_zotero_key(args["collection"], "collection")]
        return self.write_result(self.api_write("POST", "items", [note]))

    def _modify_items(self, keys: list[str], fn: Any) -> dict[str, str]:
        self._require_writes()
        clean_keys = [_validate_zotero_key(k, "key") for k in keys]
        results: dict[str, str] = {}
        for k in clean_keys:
            item, _ = self.api_get(f"items/{k}")
            patch = fn(item["data"])
            if patch is None:
                results[k] = "unchanged"
                continue
            self.api_write("PATCH", f"items/{k}", patch, version=item["version"])
            results[k] = "updated"
        return results

    def edit_tags(self, args: dict[str, Any]) -> dict[str, str]:
        add, remove = set(args.get("add", [])), set(args.get("remove", []))

        def fn(d: dict[str, Any]) -> dict[str, Any] | None:
            cur = [t for t in d.get("tags", []) if t["tag"] not in remove]
            names = {t["tag"] for t in cur}
            cur += [{"tag": t} for t in add if t not in names]
            return None if cur == d.get("tags", []) else {"tags": cur}

        return self._modify_items(args["keys"], fn)

    def set_collection(self, args: dict[str, Any]) -> dict[str, str]:
        self._require_writes()
        col = _validate_zotero_key(args["collection"], "collection")
        remove = args.get("remove", False)

        def fn(d: dict[str, Any]) -> dict[str, Any] | None:
            cols = list(d.get("collections", []))
            if remove and col in cols:
                cols.remove(col)
            elif not remove and col not in cols:
                cols.append(col)
            else:
                return None
            return {"collections": cols}

        return self._modify_items(args["keys"], fn)

    def create_collection(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_writes()
        col: dict[str, Any] = {"name": args["name"]}
        if args.get("parent"):
            col["parentCollection"] = _validate_zotero_key(args["parent"], "parent")
        return self.write_result(self.api_write("POST", "collections", [col]))

    def create_item(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_writes()
        data = dict(args["fields"])
        data["itemType"] = args["item_type"]
        if args.get("creators"):
            data["creators"] = args["creators"]
        if args.get("tags"):
            data["tags"] = [{"tag": t} for t in args["tags"]]
        if args.get("collections"):
            data["collections"] = [_validate_zotero_key(c, "collection") for c in args["collections"]]
        return self.write_result(self.api_write("POST", "items", [data]))

    def update_item(self, args: dict[str, Any]) -> dict[str, Any]:
        self._require_writes()
        clean_key = _validate_zotero_key(args["key"], "key")
        item, _ = self.api_get(f"items/{clean_key}")
        self.api_write("PATCH", f"items/{clean_key}", args["fields"], version=item["version"])
        return {"key": clean_key, "updated_fields": list(args["fields"].keys())}
