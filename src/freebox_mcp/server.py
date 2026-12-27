"""Brick 3 — the generated client.

Three bricks, one contract:
    scraper    tools/scrape.py          official docs        -> tools/cache/
    generator  tools/build*.py          cache                -> spec/freebox-openapi.json
    client     FastMCP.from_openapi()    spec                 -> MCP tools

The MCP tool surface is the **raw output** of ``FastMCP.from_openapi`` over the
generated spec. No tool is hand-added, edited, or post-processed — `create_server`
configures the generator (route maps, the authenticated client) and returns its
output verbatim. The only hand-written code is the transport the generated client
runs *on* (auth / discovery / TLS / envelope) — things no API spec can express —
and that is generic, not edited per endpoint. App registration / session login
live in the CLI (`freebox-mcp authorize`), not as injected tools.
"""

from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap

from .client import build_client
from .config import Settings, load_settings
from .credentials import open_store
from .spec import load_spec


NOT_TOOLS = r"^/(login|ws)/"


def _route_maps(settings: Settings) -> list[RouteMap]:
    """Generation parameters (not post-edits): which routes become tools.

    /login/ is the auth handshake (handled by the transport); /ws/ endpoints are
    WebSocket channels that can't work as plain HTTP tools — exclude both.
    FREEBOX_SECTIONS optionally narrows the surface by section tag.
    """
    maps = [RouteMap(pattern=NOT_TOOLS, mcp_type=MCPType.EXCLUDE)]
    if settings.include_sections:
        for section in settings.include_sections:
            maps.append(RouteMap(tags={section}, mcp_type=MCPType.TOOL))
        maps.append(RouteMap(mcp_type=MCPType.EXCLUDE))
    else:
        for section in settings.exclude_sections:
            maps.append(RouteMap(tags={section}, mcp_type=MCPType.EXCLUDE))
        maps.append(RouteMap(mcp_type=MCPType.TOOL))
    return maps


def create_server(settings: Settings | None = None) -> FastMCP:
    """Build the server. Nothing contacts the box yet: the first tool call finds it."""
    settings = settings or load_settings()
    spec = load_spec()
    client, _ = build_client(settings, open_store(settings))

    # The tool surface is the verbatim output of the generator — nothing added,
    # nothing edited afterwards.
    return FastMCP.from_openapi(
        spec,
        client=client,
        name="Freebox OS",
        route_maps=_route_maps(settings),
        validate_output=False,
    )
