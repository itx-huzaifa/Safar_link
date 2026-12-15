"""Verify the public health response through the ASGI interface."""

import asyncio
from httpx2 import ASGITransport, AsyncClient

from backend.app.main import app


async def request_health():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/health")


def test_health_check() -> None:
    response = asyncio.run(request_health())
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


