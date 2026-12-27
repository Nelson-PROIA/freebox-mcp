"""The FastMCP server's tools are the raw output of the generator — no hand-adds."""

from __future__ import annotations

from urllib.parse import unquote

import pytest
from fastmcp import Client

from freebox_mcp import server
from freebox_mcp.auth import FreeboxError
from freebox_mcp.server import create_server
from freebox_mcp.spec import load_spec


@pytest.fixture(autouse=True)
def nothing_contacts_the_box(monkeypatch):
    """Creating a server and listing its tools must work without any network."""

    def no_search(*arguments):
        raise AssertionError("the box was looked for before any call")

    monkeypatch.setattr("freebox_mcp.discovery.box_client", no_search)
    monkeypatch.setenv("FREEBOX_CREDENTIAL_STORE", "file")


def _spec_operation_ids() -> set[str]:
    spec = load_spec()
    return {
        op["operationId"]
        for item in spec["paths"].values()
        for m, op in item.items()
        if m in ("get", "post", "put", "delete")
    }


async def test_tools_are_raw_generated_output():
    mcp = create_server()
    tools = {t.name for t in await mcp.list_tools()}

    # CONTRACT: every tool is an operationId from the generated spec — nothing
    # hand-added, edited, or post-processed.
    assert tools <= _spec_operation_ids(), f"non-generated tools: {tools - _spec_operation_ids()}"
    # representative generated tools present; auth handshake excluded (transport-handled)
    assert {"get_system", "get_connection", "get_wifi_config"} <= tools
    assert not any(t.startswith(("get_login", "post_login")) for t in tools)
    assert len(tools) > 220


async def test_section_include_filter(monkeypatch):
    monkeypatch.setenv("FREEBOX_SECTIONS", "wifi,system")

    mcp = create_server()
    tools = {t.name for t in await mcp.list_tools()}

    assert tools <= _spec_operation_ids()
    assert "get_system" in tools and "get_wifi_config" in tools
    assert "get_connection" not in tools and "get_call_log" not in tools


@pytest.mark.parametrize("name", ["FREEBOX_SECTIONS", "FREEBOX_EXCLUDE_SECTIONS"])
def test_a_section_that_does_not_exist_is_refused(monkeypatch, name):
    monkeypatch.setenv(name, "wifi,contact,login")
    with pytest.raises(FreeboxError, match="named contact, login"):
        create_server()


async def test_an_address_with_slashes_is_a_valid_identifier(box, monkeypatch):
    monkeypatch.setattr(server, "build_client", lambda settings, store: (box.client(), None))
    tracker = {"task_id": 35, "announce": "udp://tracker.example.com:80/announce"}
    async with Client(create_server()) as client:
        await client.call_tool("delete_downloads_task_id_trackers_announce", tracker)

    (sent,) = box.requests
    folder, _, identifier = sent.url.raw_path.decode().rpartition("/")
    assert folder == "/api/v16/downloads/35/trackers"
    assert unquote(identifier) == tracker["announce"]
