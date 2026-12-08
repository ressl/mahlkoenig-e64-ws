"""Official local HTTPS REST + WSS client for the Mahlkönig E64 WS on LAN.

Authenticates exclusively using standard Owner credentials via
`POST https://<grinder-ip>/rest_api/login` (capturing both the Bearer JWT for
`wss://<grinder-ip>:9997` and the `PHPSESSID` cookie for `/rest_api/*`, never
storing session cookies in Home Assistant's shared CookieJar):

- Persistent or on-demand WSS telemetry over `wss://<grinder-ip>:9997/?token=<token>`
  (`RequestDriverState`, `RequestDriverConfig`, `RequestNachineInfo`, plus stock
  `GrinderAction/EspReset` and optional opt-in developer-rootfs actions).
- Local SQLite database download (`POST /rest_api/download_database`) for 100% local
  grind history, recipes, portafilters, alerts, service events, burr health & settings.
- Local machine logs (`POST /rest_api/download_machine_logs`), Wi-Fi info & RSSI scan
  (`POST /rest_api/get_wifi_info`, `POST /rest_api/scan_wifi`), version metadata
  (`GET /includeVersionInfo.php`), reboot (`POST /rest_api/reboot`), firmware update
  state (`POST /rest_api/get_fw_update_state`), and custom splash screen upload
  (`POST /upload_splash_screen.php`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
import ipaddress
import json
import logging
import re
import ssl
import time
from typing import TYPE_CHECKING, Any

import aiohttp

from .analytics import extract_live_dd_um
from .const import (
    DEV_BURR_MAX_UM,
    DEV_BURR_MIN_UM,
    LOCAL_DB_MAX_BYTES,
    LOCAL_DEFAULT_ROLE,
    LOCAL_DEV_GRINDER_ACTIONS,
    LOCAL_DEV_READ_COMMANDS,
    LOCAL_DOWNLOAD_DATABASE_PATH,
    LOCAL_DOWNLOAD_LOGS_PATH,
    LOCAL_FW_UPDATE_STATE_PATH,
    LOCAL_LOGIN_PATH,
    LOCAL_LOGS_MAX_BYTES,
    LOCAL_READ_ONLY_COMMANDS,
    LOCAL_REBOOT_PATH,
    LOCAL_SCAN_WIFI_PATH,
    LOCAL_SPLASH_MAX_BYTES,
    LOCAL_UPLOAD_SPLASH_PATH,
    LOCAL_VERSION_INFO_PATH,
    LOCAL_WIFI_INFO_PATH,
    LOCAL_WSS_ACTIVE_POLL_S,
    LOCAL_WSS_DEFAULT_PORT,
)

if TYPE_CHECKING:
    from .local_db import LocalDatabaseSnapshot

_LOGGER = logging.getLogger(__name__)

_REDACTED = "<redacted>"
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s,;]+")
_TOKEN_QUERY_RE = re.compile(r"(?i)([?&](?:token|access_token)=)[^\s'\"#]+")
_AUTH_HEADER_RE = re.compile(r"""(?i)(\bauthorization\b["']?\s*[:=]\s*["']?)([^\r\n,;{}"']+)""")
_COOKIE_RE = re.compile(r"(?i)(\bPHPSESSID=)[^\s;,'\"#]+")
_FW_VER_RE = re.compile(r"V(\d{2})\.(\d{2})\s+build\s+#(\d{1,4})", re.IGNORECASE)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_VERSION_HTML_MAX_CHARS = 16 * 1024
_HOSTNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_RESERVED_DEV_ACTION_KEYS = frozenset(
    {"actiontype", "type", "msgid", "refid", "authorization", "token", "sessionid"}
)
_AUTH_DENIED_MARKERS = ("wrong password", "access denied", "unauthorized", "invalid password", "not logged")


class LocalWssError(Exception):
    """Network or protocol error talking to the local E64 WS HTTPS/WSS endpoint."""


class LocalWssAuthError(LocalWssError):
    """Owner credentials rejected by the E64 WS local web interface."""


class LocalWssCertificateError(LocalWssError):
    """TLS certificate verification failed (mismatch, expired, or unpinned)."""


def redact_secret(value: object, secret: str = "") -> str:
    """Redact bearer tokens, cookies, and query-string secrets from logs and exceptions."""
    text = str(value)
    if secret:
        text = text.replace(secret, _REDACTED)
    text = _TOKEN_QUERY_RE.sub(rf"\1{_REDACTED}", text)
    text = _AUTH_HEADER_RE.sub(rf"\1{_REDACTED}", text)
    text = _COOKIE_RE.sub(rf"\1{_REDACTED}", text)
    return _BEARER_RE.sub(f"Bearer {_REDACTED}", text)


class _VersionTableParser(HTMLParser):
    """Linear-time O(n) HTML table parser for `/includeVersionInfo.php` (zero regex backtracking)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._curr_row: list[str] | None = None
        self._curr_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low == "tr":
            if self._curr_row:
                self.rows.append(self._curr_row)
            self._curr_row = []
            self._curr_cell = None
        elif low in ("td", "th"):
            if self._curr_row is None:
                self._curr_row = []
            self._curr_cell = []
        elif low == "br" and self._curr_cell is not None:
            self._curr_cell.append(" ")

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in ("td", "th") and self._curr_cell is not None:
            text = "".join(self._curr_cell).replace("\x00", "")
            text = " ".join(text.split())
            if self._curr_row is not None:
                self._curr_row.append(text)
            self._curr_cell = None
        elif low == "tr" and self._curr_row is not None:
            if self._curr_cell is not None:
                text = " ".join("".join(self._curr_cell).replace("\x00", "").split())
                self._curr_row.append(text)
                self._curr_cell = None
            if self._curr_row:
                self.rows.append(self._curr_row)
            self._curr_row = None

    def handle_data(self, data: str) -> None:
        if self._curr_cell is not None:
            self._curr_cell.append(data)


def parse_version_info_html(raw_html: str) -> dict[str, Any]:
    """Parse `/includeVersionInfo.php` into structured firmware/board/rootfs metadata."""
    parser = _VersionTableParser()
    parser.feed((raw_html or "")[:_VERSION_HTML_MAX_CHARS])
    parser.close()
    rows = parser.rows

    result: dict[str, Any] = {}
    for idx in range(len(rows) - 1):
        label_row = rows[idx]
        value_row = rows[idx + 1]
        for col, label in enumerate(label_row):
            upper = label.upper()
            val = value_row[col] if col < len(value_row) else ""
            if not val:
                continue
            if upper == "FW VERSION":
                result["fw_version"] = val
                m = _FW_VER_RE.search(val)
                if m:
                    major, minor, build = int(m.group(1)), int(m.group(2)), int(m.group(3))
                    result["hmi_sw_version"] = f"V{major:02d}.{minor:02d}-{build}"
                    result["bundle_version"] = f"{major}.{minor}.{build}"
                    result["version_int"] = str(major * 10_000_000 + minor * 10_000 + build)
                if "(development)" in val.lower():
                    result["rootfs_type"] = "development"
                elif "(custom)" in val.lower():
                    result["rootfs_type"] = "custom"
            elif upper == "S/N":
                result["board_serial"] = val
            elif upper == "BOARD REVISION":
                result["board_revision"] = re.sub(r"\s+\.", ".", val)
            elif upper == "ROOTFS VERSION":
                result["rootfs_version"] = val
                low = val.lower()
                if low.endswith("development") or " development" in low:
                    result["rootfs_type"] = "development"
                elif "rootfs_type" not in result and (low.endswith("custom") or " custom" in low):
                    result["rootfs_type"] = "custom"
    return result


@dataclass(slots=True)
class LocalWssSnapshot:
    """Latest snapshot read directly from the E64 WS over LAN HTTPS/REST/WSS."""

    connected: bool = False
    stream_active: bool = False
    live_dd_um: float | None = None
    driver_state: dict[str, Any] = field(default_factory=dict)
    driver_config: dict[str, Any] = field(default_factory=dict)
    machine_info: dict[str, Any] = field(default_factory=dict)
    version_info: dict[str, Any] = field(default_factory=dict)
    wifi_info: dict[str, Any] = field(default_factory=dict)
    wifi_rssi_dbm: int | None = None
    wifi_channel: int | None = None
    fw_update_state: dict[str, Any] = field(default_factory=dict)
    local_db: LocalDatabaseSnapshot | None = None
    last_error: str | None = None


def sanitize_local_host(raw_host: str) -> str:
    """Strip accidental URL schemes, paths, ports, or whitespace and reject unsafe host strings."""
    host = raw_host.strip()
    for prefix in ("https://", "http://", "wss://", "ws://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix) :]
            break
    for sep in ("/", "?", "#"):
        host = host.split(sep, 1)[0]
    host = host.strip()
    if not host or "@" in host or any(ch.isspace() for ch in host):
        return ""

    # Bracketed IPv6 e.g. "[fe80::1]:443" -> "fe80::1"
    if host.startswith("["):
        end = host.find("]")
        if end == -1:
            return ""
        inner = host[1:end]
        try:
            ipaddress.ip_address(inner)
            return inner
        except ValueError:
            return ""

    # Bare IPv6 address (contains multiple colons)
    if host.count(":") > 1:
        try:
            ipaddress.ip_address(host)
            return host
        except ValueError:
            return ""

    # Strip optional ":port" on IPv4 or hostname
    if ":" in host:
        maybe_host, maybe_port = host.rsplit(":", 1)
        if maybe_port.isdigit():
            host = maybe_host
        else:
            return ""

    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if _HOSTNAME_RE.match(host):
        return host
    return ""


def _url_host(host: str) -> str:
    """Format a sanitized host for URL interpolation (brackets IPv6 literals)."""
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def _extract_phpsessid(resp: aiohttp.ClientResponse) -> str | None:
    """Extract PHPSESSID cookie from Set-Cookie headers or aiohttp response cookies."""
    for raw_cookie in resp.headers.getall("Set-Cookie", []):
        match = re.search(r"(?i)\bPHPSESSID=([^;,\s]+)", raw_cookie)
        if match and match.group(1).strip():
            return match.group(1).strip()
    morsel = resp.cookies.get("PHPSESSID")
    if morsel is not None and morsel.value:
        return str(morsel.value).strip()
    return None


class E64WsLocalWssClient:
    """Async client for local HTTPS REST + WSS telemetry & actions on stock/dev E64 WS."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        host: str,
        password: str,
        *,
        role: str = LOCAL_DEFAULT_ROLE,
        wss_port: int = LOCAL_WSS_DEFAULT_PORT,
        verify_ssl: bool = True,
        ssl_context: ssl.SSLContext | None = None,
        timeout_s: float = 15.0,
        dev_control_enabled: bool = False,
    ) -> None:
        self._session = session
        self.host = sanitize_local_host(host)
        self._password = password
        self.role = role.strip() or LOCAL_DEFAULT_ROLE
        self.wss_port = int(wss_port)
        self.verify_ssl = bool(verify_ssl or ssl_context is not None)
        self._ssl_context = ssl_context
        self._timeout_s = timeout_s
        self.dev_control_enabled = bool(dev_control_enabled)

        self._token: str | None = None
        self._session_cookie: str | None = None
        self._token_ts: float = 0.0
        self._rest_ts: float = 0.0
        self._msg_id: int = 1
        self._auth_lock = asyncio.Lock()

    def _base_https(self, path: str) -> str:
        return f"https://{_url_host(self.host)}{path}"

    def _base_wss(self, token: str) -> str:
        return f"wss://{_url_host(self.host)}:{self.wss_port}/?token={token}"

    def _ssl_param(self) -> ssl.SSLContext | bool:
        if self._ssl_context is not None:
            return self._ssl_context
        if self.verify_ssl:
            return True
        raise LocalWssCertificateError(
            "Refusing to send E64 WS Owner credentials over unverified TLS; pin the certificate first"
        )

    def _ws_timeout(self) -> aiohttp.ClientWSTimeout:
        return aiohttp.ClientWSTimeout(ws_close=self._timeout_s)

    def _next_msg_id(self) -> int:
        mid = self._msg_id
        self._msg_id += 1
        return mid

    async def _async_login_unlocked(self) -> str:
        """Internal login routine; callers should hold `self._auth_lock`."""
        if not self._password:
            raise LocalWssAuthError(
                "An Owner password must be set on the E64 WS to use local WSS telemetry"
            )
        url = self._base_https(LOCAL_LOGIN_PATH)
        payload = {"userRole": self.role, "password": self._password}
        try:
            async with self._session.post(
                url,
                json=payload,
                ssl=self._ssl_param(),
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=self._timeout_s),
            ) as resp:
                if resp.status in (401, 403):
                    detail = await resp.text()
                    raise LocalWssAuthError(
                        redact_secret(
                            f"Local grinder login rejected (HTTP {resp.status}): {detail[:160]}"
                        )
                    )
                if resp.status == 400:
                    detail = await resp.text()
                    low = detail.lower()
                    if not low.strip() or any(m in low for m in _AUTH_DENIED_MARKERS):
                        raise LocalWssAuthError(
                            redact_secret(
                                f"Local grinder login rejected (HTTP 400): {detail[:160]}"
                            )
                        )
                    raise LocalWssError(
                        redact_secret(f"Local grinder login error (HTTP 400): {detail[:160]}")
                    )
                if resp.status >= 300:
                    raise LocalWssError(f"Local grinder login failed (HTTP {resp.status})")
                phpsessid = _extract_phpsessid(resp)
                auth_header = (
                    resp.headers.get("Authorization")
                    or resp.headers.get("authorization")
                    or ""
                )
                if not auth_header.startswith("Bearer "):
                    try:
                        body = await resp.json(content_type=None)
                    except Exception:  # noqa: BLE001
                        body = None
                    token_from_body = (
                        body.get("token") or body.get("access_token")
                        if isinstance(body, dict)
                        else None
                    )
                    if not isinstance(token_from_body, str) or not token_from_body.strip():
                        raise LocalWssAuthError("Local grinder login returned no Bearer token")
                    token = token_from_body.strip()
                else:
                    token = auth_header.removeprefix("Bearer ").strip()
        except LocalWssError:
            raise
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            raise LocalWssCertificateError(
                redact_secret(f"TLS certificate verification failed for {self.host}: {err}")
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                raise LocalWssCertificateError(
                    redact_secret(f"TLS certificate verification failed for {self.host}: {err}")
                ) from None
            raise LocalWssError(
                redact_secret(f"Could not connect to E64 WS at {self.host}: {err}")
            ) from None

        now = time.monotonic()
        self._token = token
        if phpsessid:
            self._session_cookie = phpsessid
        self._token_ts = now
        self._rest_ts = now
        return token

    async def async_login(self) -> str:
        """Authenticate with Owner credentials at POST https://<host>/rest_api/login."""
        async with self._auth_lock:
            return await self._async_login_unlocked()

    async def _async_ensure_token(self) -> str:
        # WSS token TTL is 300 s (extended by commands); refresh proactively after 250 s idle
        if self._token and (time.monotonic() - self._token_ts) <= 250:
            return self._token
        async with self._auth_lock:
            if self._token and (time.monotonic() - self._token_ts) <= 250:
                return self._token
            return await self._async_login_unlocked()

    async def _async_ensure_rest_headers(self) -> dict[str, str]:
        # PHP session TTL is 600 s; refresh proactively after 500 s idle
        if not self._session_cookie or (time.monotonic() - self._rest_ts) > 500:
            async with self._auth_lock:
                if not self._session_cookie or (time.monotonic() - self._rest_ts) > 500:
                    await self._async_login_unlocked()
        headers: dict[str, str] = {}
        if self._session_cookie:
            headers["Cookie"] = f"PHPSESSID={self._session_cookie}"
        return headers

    async def _async_https_request_bytes(
        self,
        method: str,
        path: str,
        *,
        require_auth: bool = True,
        max_bytes: int = 256 * 1024,
        data: Any = None,
        retry_auth: bool = True,
    ) -> bytes:
        """Perform a pinned-TLS HTTPS request to a local E64 WS endpoint."""
        headers: dict[str, str] = {}
        if require_auth:
            headers.update(await self._async_ensure_rest_headers())
        url = self._base_https(path)
        token = self._token or ""
        req_kwargs: dict[str, Any] = {
            "headers": headers,
            "ssl": self._ssl_param(),
            "allow_redirects": False,
            "timeout": aiohttp.ClientTimeout(total=max(self._timeout_s, 25.0)),
        }
        if data is not None:
            req_kwargs["data"] = data
        elif method.upper() == "POST":
            # Ensure Content-Length: 0 for empty POSTs to PHP rest_api.php
            req_kwargs["data"] = b""

        try:
            async with self._session.request(method.upper(), url, **req_kwargs) as resp:
                if require_auth and resp.status in (400, 401, 403):
                    is_auth_denied = resp.status in (401, 403)
                    if resp.status == 400:
                        err_body = (await resp.text()).lower()
                        is_auth_denied = not err_body.strip() or any(
                            m in err_body for m in _AUTH_DENIED_MARKERS
                        )
                    if is_auth_denied and retry_auth:
                        async with self._auth_lock:
                            self._token = None
                            self._session_cookie = None
                        return await self._async_https_request_bytes(
                            method,
                            path,
                            require_auth=require_auth,
                            max_bytes=max_bytes,
                            data=data,
                            retry_auth=False,
                        )
                    raise LocalWssError(f"Local REST {path} denied (HTTP {resp.status})")
                if resp.status >= 300:
                    raise LocalWssError(f"Local REST {path} failed (HTTP {resp.status})")

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.content.iter_chunked(65536):
                    total += len(chunk)
                    if total > max_bytes:
                        raise LocalWssError(
                            f"Local REST {path} response exceeded safety limit ({max_bytes} bytes)"
                        )
                    chunks.append(chunk)
                if require_auth and path not in (LOCAL_WIFI_INFO_PATH, LOCAL_SCAN_WIFI_PATH):
                    self._rest_ts = time.monotonic()
                return b"".join(chunks)
        except LocalWssError:
            raise
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            raise LocalWssCertificateError(
                redact_secret(f"TLS certificate verification failed for {self.host}: {err}", token)
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                raise LocalWssCertificateError(
                    redact_secret(
                        f"TLS certificate verification failed for {self.host}: {err}", token
                    )
                ) from None
            raise LocalWssError(
                redact_secret(f"Local REST request {path} failed on {self.host}: {err}", token)
            ) from None

    # ── Local HTTPS REST API Endpoints ───────────────────────────────────────

    async def async_get_version_info(self) -> dict[str, Any]:
        """Fetch and parse `/includeVersionInfo.php` (no auth required, pinned TLS)."""
        raw = await self._async_https_request_bytes(
            "GET", LOCAL_VERSION_INFO_PATH, require_auth=False, max_bytes=64 * 1024
        )
        return parse_version_info_html(raw.decode("utf-8", errors="replace"))

    async def async_download_database(self) -> bytes:
        """Download the checkpointed SQLite DB (`POST /rest_api/download_database`)."""
        return await self._async_https_request_bytes(
            "POST",
            LOCAL_DOWNLOAD_DATABASE_PATH,
            require_auth=True,
            max_bytes=LOCAL_DB_MAX_BYTES,
        )

    async def async_download_machine_logs(self) -> bytes:
        """Download the grinder's CSV logs ZIP (`POST /rest_api/download_machine_logs`)."""
        return await self._async_https_request_bytes(
            "POST",
            LOCAL_DOWNLOAD_LOGS_PATH,
            require_auth=True,
            max_bytes=LOCAL_LOGS_MAX_BYTES,
        )

    async def async_get_wifi_info(self) -> dict[str, Any]:
        """Fetch sanitized Wi-Fi station metadata (`POST /rest_api/get_wifi_info`)."""
        raw = await self._async_https_request_bytes(
            "POST", LOCAL_WIFI_INFO_PATH, require_auth=True, max_bytes=128 * 1024
        )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as err:
            raise LocalWssError(f"Invalid JSON from {LOCAL_WIFI_INFO_PATH}: {err}") from None
        data = parsed.get("data") if isinstance(parsed, dict) else None
        if not isinstance(data, dict):
            return {}
        return {
            k: data[k]
            for k in ("hostname", "mode", "staIp", "staMacAddress", "apIp", "apMacAddress")
            if k in data and data[k] not in (None, "")
        }

    async def async_scan_wifi(self) -> list[dict[str, Any]]:
        """Run an active Wi-Fi scan (`POST /rest_api/scan_wifi`) to retrieve live RSSI (dBm)."""
        raw = await self._async_https_request_bytes(
            "POST", LOCAL_SCAN_WIFI_PATH, require_auth=True, max_bytes=256 * 1024
        )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as err:
            raise LocalWssError(f"Invalid JSON from {LOCAL_SCAN_WIFI_PATH}: {err}") from None
        items = parsed.get("data") if isinstance(parsed, dict) else None
        return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

    async def async_get_fw_update_state(self) -> dict[str, Any]:
        """Fetch local firmware update status (`POST /rest_api/get_fw_update_state`)."""
        raw = await self._async_https_request_bytes(
            "POST", LOCAL_FW_UPDATE_STATE_PATH, require_auth=True, max_bytes=32 * 1024
        )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as err:
            raise LocalWssError(f"Invalid JSON from {LOCAL_FW_UPDATE_STATE_PATH}: {err}") from None
        return parsed if isinstance(parsed, dict) else {}

    async def async_reboot(self) -> dict[str, Any]:
        """Trigger a clean local grinder reboot (`POST /rest_api/reboot`, Owner cookie)."""
        raw = await self._async_https_request_bytes(
            "POST", LOCAL_REBOOT_PATH, require_auth=True, max_bytes=32 * 1024
        )
        try:
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            return {"success": True}
        return parsed if isinstance(parsed, dict) else {"success": True}

    async def async_upload_splash_screen(
        self,
        image_bytes: bytes,
        *,
        filename: str = "splash.png",
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        """Upload a custom splash screen PNG/JPEG (`POST /upload_splash_screen.php`)."""
        if not image_bytes:
            raise ValueError("Splash screen image is empty")
        if len(image_bytes) > LOCAL_SPLASH_MAX_BYTES:
            raise ValueError(
                f"Splash screen image exceeds {LOCAL_SPLASH_MAX_BYTES // (1024 * 1024)} MB limit"
            )
        if image_bytes.startswith(_PNG_MAGIC):
            content_type = "image/png"
            safe_name = "splash.png"
        elif image_bytes.startswith(_JPEG_MAGIC):
            content_type = "image/jpeg"
            safe_name = "splash.jpg"
        else:
            raise ValueError("Splash screen image must be a valid PNG or JPEG file")

        form = aiohttp.FormData()
        form.add_field(
            "splashScreenFile",
            image_bytes,
            filename=safe_name,
            content_type=content_type,
        )
        raw = await self._async_https_request_bytes(
            "POST",
            LOCAL_UPLOAD_SPLASH_PATH,
            require_auth=True,
            max_bytes=64 * 1024,
            data=form,
            retry_auth=retry_auth,
        )
        # Stock /app/www/upload_splash_screen.php appends a stray trailing '@' after '?>',
        # so decode the first JSON object with raw_decode() rather than strict json.loads().
        text = raw.decode("utf-8", errors="replace").lstrip()
        obj_start = text.find("{")
        if obj_start == -1:
            raise LocalWssError(f"Invalid JSON from {LOCAL_UPLOAD_SPLASH_PATH}: no JSON object")
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text, obj_start)
        except json.JSONDecodeError as err:
            raise LocalWssError(f"Invalid JSON from {LOCAL_UPLOAD_SPLASH_PATH}: {err}") from None
        if not isinstance(parsed, dict):
            raise LocalWssError(f"Invalid JSON from {LOCAL_UPLOAD_SPLASH_PATH}: expected object")
        if parsed.get("error"):
            raise LocalWssError(
                f"Splash screen upload rejected: {parsed.get('message') or parsed}"
            )
        return parsed

    # ── Local WSS Telemetry & Stock/Opt-In Actions (:9997) ───────────────────

    async def _async_ws_send_and_recv(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        payload: dict[str, Any],
        *,
        expected_type: str | None,
        msg_id: int,
        token: str,
    ) -> dict[str, Any] | None:
        """Send one JSON command over an open WSS socket and await its matching response."""
        await ws.send_json(payload)
        deadline = time.monotonic() + self._timeout_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise LocalWssError(f"Timed out waiting for {expected_type or payload.get('type')}")
            msg = await asyncio.wait_for(ws.receive(), timeout=remaining)
            if msg.type == aiohttp.WSMsgType.TEXT:
                try:
                    parsed = json.loads(msg.data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(parsed, dict):
                    continue
                if parsed.get("ping") is True:
                    await ws.send_json({"pong": True})
                    continue
                if (expected_type and parsed.get("type") == expected_type) or (
                    parsed.get("msgId") == msg_id
                ) or (parsed.get("refId") == msg_id):
                    self._token_ts = time.monotonic()
                    return parsed
            elif msg.type in (
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
            ):
                return None
            elif msg.type == aiohttp.WSMsgType.ERROR:
                raise LocalWssError(redact_secret(f"Local WSS error: {ws.exception()}", token))

    async def _async_ws_request(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        command_type: str,
        *,
        token: str,
    ) -> dict[str, Any] | None:
        """Send one read-only WSS command on an open socket and await its result."""
        msg_id = self._next_msg_id()
        return await self._async_ws_send_and_recv(
            ws,
            {"type": command_type, "msgId": msg_id},
            expected_type=f"{command_type}Result",
            msg_id=msg_id,
            token=token,
        )

    async def _async_send_grinder_action_raw(
        self,
        action_data: dict[str, Any],
        *,
        retry_auth: bool = True,
        close_after_send_ok: bool = False,
    ) -> dict[str, Any]:
        """Send a validated GrinderAction payload over WSS :9997 (never resends after send)."""
        token = await self._async_ensure_token()
        url = self._base_wss(token)
        msg_id = self._next_msg_id()
        payload = {"type": "GrinderAction", "data": action_data, "msgId": msg_id}
        sent = False
        try:
            async with self._session.ws_connect(
                url,
                ssl=self._ssl_param(),
                timeout=self._ws_timeout(),
                heartbeat=15.0,
                compress=0,
            ) as ws:
                sent = True
                parsed = await self._async_ws_send_and_recv(
                    ws,
                    payload,
                    expected_type="GrinderActionResult",
                    msg_id=msg_id,
                    token=token,
                )
                if parsed is not None:
                    data_obj = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
                    if data_obj.get("success") is False or parsed.get("success") is False:
                        raise LocalWssError(
                            f"Grinder rejected GrinderAction ({action_data.get('actionType')}): {parsed}"
                        )
                    return parsed
                if close_after_send_ok:
                    return {
                        "type": "GrinderActionResult",
                        "status": "sent_connection_closed",
                        "actionType": action_data.get("actionType"),
                    }
                raise LocalWssError(
                    f"Grinder closed WSS connection after sending GrinderAction "
                    f"({action_data.get('actionType')}, code={ws.close_code}); not retrying"
                )
        except LocalWssError:
            raise
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                self._token = None
                if retry_auth and not sent:
                    return await self._async_send_grinder_action_raw(
                        action_data,
                        retry_auth=False,
                        close_after_send_ok=close_after_send_ok,
                    )
            raise LocalWssError(
                redact_secret(
                    f"Local WSS GrinderAction handshake failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            raise LocalWssCertificateError(
                redact_secret(
                    f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                raise LocalWssCertificateError(
                    redact_secret(
                        f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                        token,
                    )
                ) from None
            raise LocalWssError(
                redact_secret(
                    f"Local WSS GrinderAction failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None

    async def async_reset_esp(self) -> dict[str, Any]:
        """Trigger stock-firmware ESP Wi-Fi co-processor reset (`GrinderAction/EspReset`)."""
        return await self._async_send_grinder_action_raw(
            {"actionType": "EspReset"},
            close_after_send_ok=True,
        )

    async def async_send_dev_grinder_action(
        self,
        action_type: str,
        extra_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send an opt-in developer-rootfs `GrinderAction` with hard safety validation."""
        if not self.dev_control_enabled:
            raise LocalWssError(
                "Developer-mode WSS control is disabled. Enable 'Local developer-mode WSS control' "
                "in integration options only if your grinder runs a development RootFS."
            )
        if action_type not in LOCAL_DEV_GRINDER_ACTIONS:
            raise ValueError(f"Unsupported developer GrinderAction: {action_type}")

        cleaned_extra: dict[str, Any] = {}
        if extra_data is not None:
            if not isinstance(extra_data, dict):
                raise ValueError("Developer GrinderAction extra_data must be a dict")
            for k, v in extra_data.items():
                if not isinstance(k, str) or k.lower() in _RESERVED_DEV_ACTION_KEYS:
                    raise ValueError(f"Reserved or invalid GrinderAction key: {k!r}")
                cleaned_extra[k] = v

        # Build final payload with immutable actionType (cannot be overwritten by extra_data!)
        action_data: dict[str, Any] = {**cleaned_extra, "actionType": action_type}

        # Validate the FINAL payload dict
        if action_data["actionType"] not in LOCAL_DEV_GRINDER_ACTIONS:
            raise ValueError(f"Unsupported developer GrinderAction: {action_data['actionType']}")

        # Hard safety bounds for motorized burr distance movement (prevents burr contact!)
        if action_data["actionType"] == "SetAgsaTargetDdValue":
            raw_dum = action_data.get("targetDdValue")
            if isinstance(raw_dum, bool) or not isinstance(raw_dum, (int, float)):
                raise ValueError("SetAgsaTargetDdValue requires integer targetDdValue (0.1 µm)")
            dum_int = int(round(float(raw_dum)))
            min_dum = int(round(DEV_BURR_MIN_UM * 10))
            max_dum = int(round(DEV_BURR_MAX_UM * 10))
            if not (min_dum <= dum_int <= max_dum):
                raise ValueError(
                    f"Refusing unsafe targetDdValue={dum_int} "
                    f"(allowed range {min_dum}..{max_dum}, i.e. {DEV_BURR_MIN_UM}..{DEV_BURR_MAX_UM} µm)"
                )
            action_data["targetDdValue"] = dum_int

        return await self._async_send_grinder_action_raw(action_data)

    async def async_set_target_burr_um(self, target_um: float) -> dict[str, Any]:
        """Move burrs to `target_um` µm (opt-in dev RootFS only; hard safety floor 50 µm)."""
        if not (DEV_BURR_MIN_UM <= float(target_um) <= DEV_BURR_MAX_UM):
            raise ValueError(
                f"Target burr distance {target_um} µm is outside safe range "
                f"{DEV_BURR_MIN_UM}..{DEV_BURR_MAX_UM} µm"
            )
        dum = int(round(float(target_um) * 10))
        return await self.async_send_dev_grinder_action(
            "SetAgsaTargetDdValue", {"targetDdValue": dum}
        )

    async def async_query_command(
        self,
        command_type: str,
        *,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        """Execute a single read-only WSS command and return its response dict."""
        allowed = set(LOCAL_READ_ONLY_COMMANDS)
        if self.dev_control_enabled:
            allowed.update(LOCAL_DEV_READ_COMMANDS)
        if command_type not in allowed:
            raise ValueError(f"Unsupported local read-only command: {command_type}")

        token = await self._async_ensure_token()
        url = self._base_wss(token)

        try:
            async with self._session.ws_connect(
                url,
                ssl=self._ssl_param(),
                timeout=self._ws_timeout(),
                heartbeat=15.0,
                compress=0,
            ) as ws:
                parsed = await self._async_ws_request(ws, command_type, token=token)
                if parsed is not None:
                    return parsed
                if retry_auth:
                    self._token = None
                    return await self.async_query_command(command_type, retry_auth=False)
                raise LocalWssError(
                    f"Grinder closed WSS connection on {command_type} (code={ws.close_code})"
                )
        except LocalWssError:
            raise
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                self._token = None
                if retry_auth:
                    return await self.async_query_command(command_type, retry_auth=False)
            raise LocalWssError(
                redact_secret(
                    f"Local WSS handshake failed for {self.host}:{self.wss_port}: {err}", token
                )
            ) from None
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            raise LocalWssCertificateError(
                redact_secret(
                    f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                raise LocalWssCertificateError(
                    redact_secret(
                        f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                        token,
                    )
                ) from None
            raise LocalWssError(
                redact_secret(
                    f"Local WSS connection failed for {self.host}:{self.wss_port}: {err}", token
                )
            ) from None

    async def async_fetch_snapshot(
        self, *, include_config: bool = False, retry_auth: bool = True
    ) -> LocalWssSnapshot:
        """Fetch live driver state (+ machine info / optional config) over a single WSS session."""
        token = await self._async_ensure_token()
        url = self._base_wss(token)
        commands = ["RequestDriverState", "RequestNachineInfo"]
        if include_config:
            commands.append("RequestDriverConfig")

        snapshot = LocalWssSnapshot()
        try:
            async with self._session.ws_connect(
                url,
                ssl=self._ssl_param(),
                timeout=self._ws_timeout(),
                compress=0,
            ) as ws:
                snapshot.connected = True
                for cmd in commands:
                    parsed = await self._async_ws_request(ws, cmd, token=token)
                    if parsed is None:
                        if snapshot.driver_state:
                            return snapshot
                        self._token = None
                        if retry_auth:
                            return await self.async_fetch_snapshot(
                                include_config=include_config, retry_auth=False
                            )
                        raise LocalWssError(f"Grinder closed WSS session (code={ws.close_code})")
                    if cmd == "RequestDriverState":
                        snapshot.driver_state = parsed
                        snapshot.live_dd_um = extract_live_dd_um(parsed)
                    elif cmd == "RequestNachineInfo":
                        snapshot.machine_info = parsed
                    elif cmd == "RequestDriverConfig":
                        snapshot.driver_config = parsed
        except LocalWssAuthError:
            raise
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            msg = redact_secret(
                f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                token,
            )
            snapshot.connected = False
            snapshot.last_error = msg
            raise LocalWssCertificateError(msg) from None
        except LocalWssError as err:
            snapshot.connected = False
            snapshot.last_error = str(err)
            raise
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                self._token = None
                if retry_auth:
                    return await self.async_fetch_snapshot(
                        include_config=include_config, retry_auth=False
                    )
            msg = redact_secret(
                f"Local WSS handshake error on {self.host}:{self.wss_port}: {err}", token
            )
            snapshot.connected = False
            snapshot.last_error = msg
            raise LocalWssError(msg) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                msg = redact_secret(
                    f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
                snapshot.connected = False
                snapshot.last_error = msg
                raise LocalWssCertificateError(msg) from None
            msg = redact_secret(f"Local WSS error on {self.host}:{self.wss_port}: {err}", token)
            snapshot.connected = False
            snapshot.last_error = msg
            raise LocalWssError(msg) from None

        return snapshot

    async def async_stream_driver_state(
        self,
        on_update: Callable[[LocalWssSnapshot], Any],
        *,
        idle_interval_s: float = 5.0,
        active_interval_s: float = LOCAL_WSS_ACTIVE_POLL_S,
        stop_event: asyncio.Event | None = None,
    ) -> None:
        """Maintain a persistent WSS session polling live driver state with adaptive cadence.

        Polls `RequestDriverConfig` and `RequestNachineInfo` once on connect, then polls
        `RequestDriverState` at `idle_interval_s` (accelerating to `active_interval_s` = 0.5 s
        whenever the grinder is not Idle or live scale weight indicates an active portafilter/grind).
        """
        token = await self._async_ensure_token()
        url = self._base_wss(token)
        idle_delay = max(1.0, float(idle_interval_s))
        active_delay = max(0.25, min(idle_delay, float(active_interval_s)))

        try:
            async with self._session.ws_connect(
                url,
                ssl=self._ssl_param(),
                timeout=self._ws_timeout(),
                heartbeat=20.0,
                compress=0,
            ) as ws:
                cached_config: dict[str, Any] = {}
                cached_info: dict[str, Any] = {}

                info_res = await self._async_ws_request(ws, "RequestNachineInfo", token=token)
                if info_res is None:
                    self._token = None
                    raise LocalWssError(
                        f"Grinder closed WSS session on connect (code={ws.close_code})"
                    )
                cached_info = info_res

                cfg_res = await self._async_ws_request(ws, "RequestDriverConfig", token=token)
                if cfg_res is not None:
                    cached_config = cfg_res

                while stop_event is None or not stop_event.is_set():
                    state_res = await self._async_ws_request(ws, "RequestDriverState", token=token)
                    if state_res is None:
                        self._token = None
                        raise LocalWssError(
                            f"Grinder closed persistent WSS session (code={ws.close_code})"
                        )

                    snap = LocalWssSnapshot(
                        connected=True,
                        stream_active=True,
                        live_dd_um=extract_live_dd_um(state_res),
                        driver_state=state_res,
                        driver_config=cached_config,
                        machine_info=cached_info,
                    )
                    res = on_update(snap)
                    if asyncio.iscoroutine(res):
                        await res

                    driver_data = (
                        state_res.get("data")
                        if isinstance(state_res.get("data"), dict)
                        else {}
                    )
                    grind_state = str(driver_data.get("grindState") or "Idle")
                    scale_g = driver_data.get("grindCurrentWeightGr")
                    is_active = grind_state.lower() != "idle" or (
                        isinstance(scale_g, (int, float))
                        and not isinstance(scale_g, bool)
                        and abs(float(scale_g)) >= 5.0
                    )
                    wait_s = active_delay if is_active else idle_delay

                    wait_deadline = time.monotonic() + wait_s
                    while stop_event is None or not stop_event.is_set():
                        rem = wait_deadline - time.monotonic()
                        if rem <= 0:
                            break
                        try:
                            msg = await asyncio.wait_for(ws.receive(), timeout=rem)
                        except TimeoutError:
                            break
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            try:
                                parsed = json.loads(msg.data)
                            except json.JSONDecodeError:
                                continue
                            if isinstance(parsed, dict) and parsed.get("ping") is True:
                                await ws.send_json({"pong": True})
                        elif msg.type in (
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.CLOSING,
                        ):
                            self._token = None
                            raise LocalWssError(
                                f"Grinder closed persistent WSS session (code={ws.close_code})"
                            )
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            raise LocalWssError(
                                redact_secret(f"Local WSS stream error: {ws.exception()}", token)
                            )
        except LocalWssError:
            raise
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                self._token = None
            raise LocalWssError(
                redact_secret(
                    f"Local WSS stream handshake failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None
        except (aiohttp.ClientConnectorCertificateError, ssl.SSLCertVerificationError) as err:
            raise LocalWssCertificateError(
                redact_secret(
                    f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                    token,
                )
            ) from None
        except (aiohttp.ClientError, TimeoutError, OSError) as err:
            if isinstance(getattr(err, "__cause__", None), ssl.SSLCertVerificationError):
                raise LocalWssCertificateError(
                    redact_secret(
                        f"TLS certificate verification failed for {self.host}:{self.wss_port}: {err}",
                        token,
                    )
                ) from None
            raise LocalWssError(
                redact_secret(
                    f"Local WSS stream failed for {self.host}:{self.wss_port}: {err}", token
                )
            ) from None
