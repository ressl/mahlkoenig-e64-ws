"""Official local HTTPS + WSS read-only client for the Mahlkönig E64 WS on LAN.

Authenticates exclusively using standard Owner credentials via
`POST https://<grinder-ip>/rest_api/login` and queries stock-firmware read-only
telemetry over `wss://<grinder-ip>:9997/?token=<token>` (e.g. live burr distance
`ddValueDum` in µm via `RequestDriverState`, `RequestDriverConfig`, and
`RequestNachineInfo`).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import re
import ssl
import time
from typing import Any

import aiohttp

from .analytics import extract_live_dd_um
from .const import (
    LOCAL_DEFAULT_ROLE,
    LOCAL_LOGIN_PATH,
    LOCAL_READ_ONLY_COMMANDS,
    LOCAL_WSS_DEFAULT_PORT,
)

_LOGGER = logging.getLogger(__name__)

_REDACTED = "<redacted>"
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[^\s,;]+")
_TOKEN_QUERY_RE = re.compile(r"(?i)([?&](?:token|access_token)=)[^\s'\"#]+")
_AUTH_HEADER_RE = re.compile(r"""(?i)(\bauthorization\b["']?\s*[:=]\s*["']?)([^\r\n,;{}"']+)""")


class LocalWssError(Exception):
    """Network or protocol error talking to the local E64 WS WSS endpoint."""


class LocalWssAuthError(LocalWssError):
    """Owner credentials rejected by the E64 WS local web interface."""


class LocalWssCertificateError(LocalWssError):
    """TLS certificate verification failed (mismatch, expired, or unpinned)."""


def redact_secret(value: object, secret: str = "") -> str:
    """Redact bearer tokens and query-string secrets from logs and exceptions."""
    text = str(value)
    if secret:
        text = text.replace(secret, _REDACTED)
    text = _TOKEN_QUERY_RE.sub(rf"\1{_REDACTED}", text)
    text = _AUTH_HEADER_RE.sub(rf"\1{_REDACTED}", text)
    return _BEARER_RE.sub(f"Bearer {_REDACTED}", text)


@dataclass(slots=True)
class LocalWssSnapshot:
    """Latest read-only snapshot read directly from the E64 WS over LAN WSS."""

    connected: bool = False
    live_dd_um: float | None = None
    driver_state: dict[str, Any] = field(default_factory=dict)
    driver_config: dict[str, Any] = field(default_factory=dict)
    machine_info: dict[str, Any] = field(default_factory=dict)
    last_error: str | None = None


def sanitize_local_host(raw_host: str) -> str:
    """Strip accidental URL schemes, paths, or whitespace from a grinder host/IP."""
    host = raw_host.strip()
    for prefix in ("https://", "http://", "wss://", "ws://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix) :]
            break
    host = host.split("/", 1)[0].strip()
    return host


class E64WsLocalWssClient:
    """Async client for local read-only HTTPS/WSS telemetry on stock E64 WS."""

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
    ) -> None:
        self._session = session
        self.host = sanitize_local_host(host)
        self._password = password
        self.role = role.strip() or LOCAL_DEFAULT_ROLE
        self.wss_port = int(wss_port)
        self.verify_ssl = bool(verify_ssl or ssl_context is not None)
        self._ssl_context = ssl_context
        self._timeout_s = timeout_s

        self._token: str | None = None
        self._token_ts: float = 0.0
        self._msg_id: int = 1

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

    async def async_login(self) -> str:
        """Authenticate with Owner credentials at POST https://<host>/rest_api/login."""
        if not self._password:
            raise LocalWssAuthError(
                "An Owner password must be set on the E64 WS to use local WSS telemetry"
            )
        url = f"https://{self.host}{LOCAL_LOGIN_PATH}"
        payload = {"userRole": self.role, "password": self._password}
        try:
            async with self._session.post(
                url,
                json=payload,
                ssl=self._ssl_param(),
                timeout=aiohttp.ClientTimeout(total=self._timeout_s),
            ) as resp:
                if resp.status in (400, 401, 403):
                    detail = await resp.text()
                    raise LocalWssAuthError(
                        redact_secret(f"Local grinder login rejected (HTTP {resp.status}): {detail[:160]}")
                    )
                if resp.status >= 400:
                    raise LocalWssError(f"Local grinder login failed (HTTP {resp.status})")
                auth_header = resp.headers.get("Authorization") or resp.headers.get("authorization") or ""
                if not auth_header.startswith("Bearer "):
                    # Some firmware versions may also return token in JSON body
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
            raise LocalWssError(redact_secret(f"Could not connect to E64 WS at {self.host}: {err}")) from None

        self._token = token
        self._token_ts = time.monotonic()
        return token

    async def _async_ensure_token(self) -> str:
        if not self._token or (time.monotonic() - self._token_ts) > 600:
            return await self.async_login()
        return self._token

    async def async_query_command(
        self,
        command_type: str,
        *,
        retry_auth: bool = True,
    ) -> dict[str, Any]:
        """Execute a single stock read-only WSS command and return its response dict."""
        if command_type not in LOCAL_READ_ONLY_COMMANDS:
            raise ValueError(f"Unsupported local read-only command: {command_type}")

        token = await self._async_ensure_token()
        url = f"wss://{self.host}:{self.wss_port}/?token={token}"
        expected_type = f"{command_type}Result"
        msg_id = self._next_msg_id()
        request_msg = {"type": command_type, "msgId": msg_id}

        try:
            async with self._session.ws_connect(
                url,
                ssl=self._ssl_param(),
                timeout=self._ws_timeout(),
                heartbeat=15.0,
                compress=0,
            ) as ws:
                await ws.send_json(request_msg)
                deadline = time.monotonic() + self._timeout_s
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise LocalWssError(f"Timed out waiting for {expected_type}")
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
                        if parsed.get("type") == expected_type or parsed.get("msgId") == msg_id:
                            return parsed
                    elif msg.type in (
                        aiohttp.WSMsgType.CLOSE,
                        aiohttp.WSMsgType.CLOSED,
                        aiohttp.WSMsgType.CLOSING,
                    ):
                        if retry_auth:
                            self._token = None
                            return await self.async_query_command(command_type, retry_auth=False)
                        raise LocalWssError(
                            f"Grinder closed WSS connection on {command_type} (code={ws.close_code})"
                        )
                    elif msg.type == aiohttp.WSMsgType.ERROR:
                        raise LocalWssError(
                            redact_secret(f"Local WSS error: {ws.exception()}", token)
                        )
        except LocalWssError:
            raise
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
                redact_secret(f"Local WSS connection failed for {self.host}:{self.wss_port}: {err}", token)
            ) from None

    async def async_fetch_snapshot(
        self, *, include_config: bool = False, retry_auth: bool = True
    ) -> LocalWssSnapshot:
        """Fetch live driver state (+ machine info / optional config) over a single WSS session."""
        token = await self._async_ensure_token()
        url = f"wss://{self.host}:{self.wss_port}/?token={token}"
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
                    msg_id = self._next_msg_id()
                    expected = f"{cmd}Result"
                    await ws.send_json({"type": cmd, "msgId": msg_id})
                    deadline = time.monotonic() + self._timeout_s
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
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
                            if parsed.get("type") == expected or parsed.get("msgId") == msg_id:
                                if cmd == "RequestDriverState":
                                    snapshot.driver_state = parsed
                                    snapshot.live_dd_um = extract_live_dd_um(parsed)
                                elif cmd == "RequestNachineInfo":
                                    snapshot.machine_info = parsed
                                elif cmd == "RequestDriverConfig":
                                    snapshot.driver_config = parsed
                                break
                        elif msg.type in (
                            aiohttp.WSMsgType.CLOSE,
                            aiohttp.WSMsgType.CLOSED,
                            aiohttp.WSMsgType.CLOSING,
                        ):
                            if snapshot.driver_state:
                                # Already got live driver state; secondary command closed socket
                                return snapshot
                            self._token = None
                            if retry_auth:
                                return await self.async_fetch_snapshot(
                                    include_config=include_config, retry_auth=False
                                )
                            raise LocalWssError(
                                f"Grinder closed WSS session (code={ws.close_code})"
                            )
                        elif msg.type == aiohttp.WSMsgType.ERROR:
                            raise LocalWssError(
                                redact_secret(f"Local WSS error: {ws.exception()}", token)
                            )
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
