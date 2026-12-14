"""Isolated HTTP sessions for the grinder's local login."""

from collections.abc import Iterator
from contextlib import contextmanager

import aiohttp
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession


@callback
def async_create_local_session(
    hass: HomeAssistant, *, auto_cleanup: bool = True
) -> aiohttp.ClientSession:
    """Keep the grinder's session cookie exclusively in E64WsLocalWssClient."""
    return async_create_clientsession(
        hass, auto_cleanup=auto_cleanup, cookie_jar=aiohttp.DummyCookieJar()
    )


@contextmanager
def local_flow_session(hass: HomeAssistant) -> Iterator[aiohttp.ClientSession]:
    """Release a short-lived login session without closing HA's shared connector."""
    session = async_create_local_session(hass, auto_cleanup=False)
    try:
        yield session
    finally:
        session.detach()
