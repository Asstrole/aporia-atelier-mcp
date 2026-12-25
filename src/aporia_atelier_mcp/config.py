"""Environment-driven configuration, loopback enforcement, and path confinement."""
from __future__ import annotations

import ipaddress
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}

_BLOCKED_NAME_RE = re.compile(
    r"(?:credentials|local_api_key|secrets?\.json|private.*local.*only|_irb_key_local_only|pseudonyms\.json|\.env(?:\..+)?$)",
    re.IGNORECASE,
)


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    lower = raw.strip().lower()
    if lower in _TRUE_VALUES:
        return True
    if lower in _FALSE_VALUES:
        return False
    return default


def is_loopback_host(host: str) -> bool:
    """Return True strictly for loopback hostnames/addresses."""
    h = (host or "").strip().lower()
    if h == "localhost":
        return True
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def validate_bind_host(host: str, allow_non_loopback: bool = False) -> str:
    """Refuse non-loopback binds unless explicitly opted in."""
    clean = (host or "127.0.0.1").strip()
    if not clean:
        clean = "127.0.0.1"
    if not is_loopback_host(clean) and not allow_non_loopback:
        raise ValueError(
            f"Refusing to bind HTTP bridge to non-loopback host {clean!r}. "
            "Set APORIA_ALLOW_NON_LOOPBACK=1 to override explicitly."
        )
    return clean


def resolve_within_root(root: Path, rel_path: str) -> Path:
    """Resolve rel_path strictly inside root, rejecting traversal and symlink escapes."""
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("Path must be a non-empty relative path.")
    if "\x00" in rel_path:
        raise ValueError("Path contains null byte.")
    normalized = rel_path.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:/", normalized):
        raise ValueError("Absolute paths are not permitted.")
    parts = [p for p in normalized.split("/") if p != ""]
    if any(p == ".." for p in parts):
        raise ValueError("Path traversal ('..') is not permitted.")

    root_resolved = root.resolve()
    target = (root_resolved / normalized).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Path escapes configured root: {rel_path!r}") from exc
    return target


def is_blocked_vault_path(rel_path: str, config_dir: str = ".obsidian") -> bool:
    """Block config dirs, git metadata, env files, and credential/secret paths."""
    normalized = (rel_path or "").replace("\\", "/").lstrip("/")
    if not normalized:
        return True
    parts = [p for p in normalized.split("/") if p]
    cfg_lower = (config_dir or ".obsidian").strip("/").lower()
    if parts and parts[0].lower() in {cfg_lower, ".obsidian", ".git", ".trash", "_irb_key_local_only"}:
        return True
    for part in parts:
        pl = part.lower()
        if pl in {".git", ".env", "_irb_key_local_only"} or _BLOCKED_NAME_RE.search(part):
            return True
    return False


@dataclass(frozen=True)
class AporiaConfig:
    zotero_base_url: str
    zotero_library: str
    zotero_data_dir: Path | None
    zotero_local_api_key: str | None
    zotero_timeout: float
    obsidian_vault_path: Path | None
    obsidian_config_dir: str
    data_dir: Path
    config_dir: Path
    mcp_host: str
    mcp_port: int
    allow_non_loopback: bool
    http_token: str | None
    cors_origin: str
    allow_writes: bool

    @property
    def key_file(self) -> Path:
        return self.config_dir / "local_api_key"

    @property
    def packets_dir(self) -> Path:
        return self.data_dir / "packets"

    @property
    def ledger_file(self) -> Path:
        return self.data_dir / "ledger.json"

    @property
    def inbox_file(self) -> Path:
        return self.data_dir / "inbox.json"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "AporiaConfig":
        e = env if env is not None else os.environ
        xdg_data = Path(e.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        xdg_cfg = Path(e.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))

        raw_data = e.get("APORIA_DATA_DIR") or e.get("ZOTERO_NOTEBOOKLM_DIR")
        data_dir = Path(raw_data).expanduser() if raw_data else (xdg_data / "aporia-atelier-mcp")

        raw_cfg = e.get("APORIA_CONFIG_DIR")
        config_dir = Path(raw_cfg).expanduser() if raw_cfg else (xdg_cfg / "aporia-atelier-mcp")

        raw_zdata = (e.get("ZOTERO_DATA_DIR") or "").strip()
        zdata_dir = Path(raw_zdata).expanduser() if raw_zdata else None

        raw_vault = (e.get("OBSIDIAN_VAULT_PATH") or "").strip()
        vault_path = Path(raw_vault).expanduser() if raw_vault else None

        try:
            timeout = max(1.0, min(300.0, float(e.get("ZOTERO_TIMEOUT") or "30")))
        except ValueError:
            timeout = 30.0

        try:
            port = max(0, min(65535, int(e.get("APORIA_MCP_PORT") or "23120")))
        except ValueError:
            port = 23120

        token = (e.get("APORIA_HTTP_TOKEN") or "").strip() or None
        api_key = (e.get("ZOTERO_LOCAL_API_KEY") or "").strip() or None

        return cls(
            zotero_base_url=(e.get("ZOTERO_BASE_URL") or "http://127.0.0.1:23119").rstrip("/"),
            zotero_library=(e.get("ZOTERO_LIBRARY") or "users/0").strip("/"),
            zotero_data_dir=zdata_dir,
            zotero_local_api_key=api_key,
            zotero_timeout=timeout,
            obsidian_vault_path=vault_path,
            obsidian_config_dir=(e.get("OBSIDIAN_CONFIG_DIR") or ".obsidian").strip("/") or ".obsidian",
            data_dir=data_dir,
            config_dir=config_dir,
            mcp_host=(e.get("APORIA_MCP_HOST") or "127.0.0.1").strip() or "127.0.0.1",
            mcp_port=port,
            allow_non_loopback=_parse_bool(e.get("APORIA_ALLOW_NON_LOOPBACK"), False),
            http_token=token,
            cors_origin=(e.get("APORIA_CORS_ORIGIN") or "http://127.0.0.1").strip() or "http://127.0.0.1",
            allow_writes=_parse_bool(e.get("APORIA_MCP_ALLOW_WRITES"), True),
        )

    def safe_summary(self) -> dict[str, object]:
        """Return diagnostic summary with zero secret values."""
        return {
            "zotero_base_url": self.zotero_base_url,
            "zotero_library": self.zotero_library,
            "zotero_data_dir_configured": self.zotero_data_dir is not None,
            "zotero_local_api_key_set": self.zotero_local_api_key is not None,
            "obsidian_vault_configured": self.obsidian_vault_path is not None,
            "obsidian_config_dir": self.obsidian_config_dir,
            "data_dir_configured": str(self.data_dir.name),
            "mcp_host": self.mcp_host,
            "mcp_port": self.mcp_port,
            "allow_non_loopback": self.allow_non_loopback,
            "http_token_set": self.http_token is not None,
            "cors_origin": self.cors_origin,
            "allow_writes": self.allow_writes,
        }
