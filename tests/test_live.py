"""Opt-in live tests against a real Freebox.

Run with:  FREEBOX_TEST=1 uv run pytest -m live
Requires the app to be authorized already (`freebox-mcp authorize`).
"""

from __future__ import annotations

import os

import pytest

from freebox_mcp.client import build_client
from freebox_mcp.config import load_settings
from freebox_mcp.credentials import open_store

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not os.environ.get("FREEBOX_TEST"), reason="set FREEBOX_TEST=1 to run"),
]


async def test_live_session_and_system():
    settings = load_settings()
    client, connection = build_client(settings, open_store(settings))
    try:
        link = await connection.link()
        assert link.credentials, "run `freebox-mcp authorize` first"
        resp = await client.get("/system/")
    finally:
        await client.aclose()

    assert "firmware_version" in resp.json()
    assert isinstance(connection.permissions, dict) and connection.permissions
