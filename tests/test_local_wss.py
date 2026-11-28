"""Tests for the official local on-grinder HTTPS / WSS client."""

from __future__ import annotations

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from aioresponses import aioresponses
import pytest

from custom_components.mahlkoenig_e64_ws.const import LOCAL_LOGIN_PATH
from custom_components.mahlkoenig_e64_ws.local_wss import (
    E64WsLocalWssClient,
    LocalWssAuthError,
    redact_secret,
    sanitize_local_host,
)


def test_sanitize_local_host() -> None:
    """Verify accidental URL schemes and paths are stripped from grinder host input."""
    assert sanitize_local_host("172.23.10.187") == "172.23.10.187"
    assert sanitize_local_host("https://172.23.10.187/") == "172.23.10.187"
    assert sanitize_local_host("http://172.23.10.187/login.php") == "172.23.10.187"
    assert sanitize_local_host("  wss://172.23.10.187/  ") == "172.23.10.187"


def test_redact_secret_strips_tokens() -> None:
    """Verify tokens never leak via URL query strings or Authorization headers."""
    secret = "super-secret-token-123"
    line = (
        f"GET wss://192.168.1.50:9997/?token={secret}&foo=1 "
        f"Authorization: Bearer {secret}"
    )
    cleaned = redact_secret(line, secret)
    assert secret not in cleaned
    assert "<redacted>" in cleaned


@pytest.mark.asyncio
async def test_local_wss_login_success_and_auth_error() -> None:
    """Verify official Owner login extracts Bearer token and rejects bad credentials."""
    with aioresponses() as mocked:
        mocked.post(
            f"https://192.168.1.50{LOCAL_LOGIN_PATH}",
            status=200,
            headers={"Authorization": "Bearer owner-jwt-xyz"},
        )
        mocked.post(
            f"https://192.168.1.50{LOCAL_LOGIN_PATH}",
            status=400,
            body="Wrong password!",
        )
        async with aiohttp.ClientSession() as session:
            client = E64WsLocalWssClient(session, "192.168.1.50", "correct-pass")
            token = await client.async_login()
            assert token == "owner-jwt-xyz"

            bad_client = E64WsLocalWssClient(session, "192.168.1.50", "wrong-pass")
            with pytest.raises(LocalWssAuthError):
                await bad_client.async_login()


@pytest.mark.asyncio
async def test_local_wss_rejects_empty_password_and_non_readonly_command() -> None:
    """Verify strict refusal of empty password (no workarounds) and non-read-only commands."""
    async with aiohttp.ClientSession() as session:
        client = E64WsLocalWssClient(session, "192.168.1.50", "")
        with pytest.raises(LocalWssAuthError):
            await client.async_login()

        client2 = E64WsLocalWssClient(session, "192.168.1.50", "owner-pass")
        with pytest.raises(ValueError):
            await client2.async_query_command("GrinderAction")


@pytest.mark.asyncio
async def test_local_wss_query_and_snapshot_over_websocket(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> None:
    """Verify ping/pong heartbeat handling and live ddValueDum extraction over WebSocket."""

    async def ws_handler(request: web.Request) -> web.WebSocketResponse:
        assert request.query.get("token") == "tok-123"
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({"ping": True})
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            data = msg.json()
            if data.get("pong") is True:
                continue
            cmd = data.get("type")
            mid = data.get("msgId")
            if cmd == "RequestDriverState":
                await ws.send_json(
                    {
                        "type": "RequestDriverStateResult",
                        "msgId": mid,
                        "data": {"refId": 1, "ddValueDum": 318},
                    }
                )
            elif cmd == "RequestNachineInfo":
                await ws.send_json(
                    {
                        "type": "RequestNachineInfoResult",
                        "msgId": mid,
                        "data": {"serial": "E64-LOCAL-9", "swVersion": "V01.16"},
                    }
                )
        return ws

    app = web.Application()
    app.router.add_get("/", ws_handler)

    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        client = E64WsLocalWssClient(
            session, server.host, "owner-pass", wss_port=server.port
        )
        client._token = "tok-123"
        client._token_ts = 1e12  # valid cached token

        # Patch ws_connect URL from wss:// to ws:// for plain local TestServer
        orig_ws_connect = session.ws_connect

        def _plain_ws_connect(url: str, **kwargs):
            return orig_ws_connect(url.replace("wss://", "ws://"), **kwargs)

        monkeypatch.setattr(session, "ws_connect", _plain_ws_connect)

        snap = await client.async_fetch_snapshot()
        assert snap.connected is True
        assert snap.live_dd_um == 31.8
        assert snap.machine_info["data"]["serial"] == "E64-LOCAL-9"
