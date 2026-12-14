"""Use the test helpers that match each supported Home Assistant generation."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import sys
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
from yarl import URL

if sys.version_info >= (3, 14, 2):
    from pytest_homeassistant.common import MockConfigEntry, MockUser, async_fire_time_changed
    from pytest_homeassistant.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )
else:
    from pytest_homeassistant_custom_component.common import (
        MockConfigEntry,
        MockUser,
        async_fire_time_changed,
    )
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMocker,
        AiohttpClientMockResponse,
    )

__all__ = ["MockConfigEntry", "MockUser", "async_fire_time_changed", "mock_http_session", "post_sequence"]


@asynccontextmanager
async def mock_http_session() -> AsyncIterator[tuple[AiohttpClientMocker, aiohttp.ClientSession]]:
    """Bind only the session under test to Home Assistant's HTTP mocker."""
    mocked = AiohttpClientMocker()
    async with mocked.create_session(asyncio.get_running_loop()) as session:
        yield mocked, session


def post_sequence(mocked: AiohttpClientMocker, url: str, *responses: dict[str, Any]) -> None:
    """Return successive responses when a client calls the same route again."""
    replies = [AiohttpClientMockResponse("post", URL(url), **kwargs) for kwargs in responses]
    mocked.post(url, side_effect=AsyncMock(side_effect=replies))
