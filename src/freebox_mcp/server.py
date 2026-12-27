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

import re
from collections import Counter
from typing import Any, cast

from fastmcp import FastMCP
from fastmcp.server.providers.openapi import MCPType, RouteMap

from .auth import FreeboxError
from .client import build_client
from .config import Settings, load_settings
from .credentials import open_store
from .spec import load_spec

NOT_TOOLS = r"^/(login|ws)/"


def tool_sections(spec: dict) -> Counter[str]:
    """How many tools each API section holds, read from the generated spec."""
    return Counter(
        tag
        for path, operations in spec["paths"].items()
        if not re.match(NOT_TOOLS, path)
        for operation in operations.values()
        for tag in operation.get("tags", [])
    )


def _check_sections(settings: Settings, spec: dict) -> None:
    """Refuse a section that does not exist: ignoring it could expose tools meant to be hidden."""
    asked = {*settings.include_sections, *settings.exclude_sections}
    unknown = sorted(asked - set(tool_sections(spec)))
    if unknown:
        raise FreeboxError(
            f"There is no API section named {', '.join(unknown)}. `freebox-mcp sections` lists "
            "the names that FREEBOX_SECTIONS and FREEBOX_EXCLUDE_SECTIONS accept.",
            "invalid_setting",
        )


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
    """Build the server. Nothing contacts the box yet: the first tool call finds it.

    FastMCP 4 is written for ``httpx2`` clients and still accepts the ``httpx`` one built here.
    """
    settings = settings or load_settings()
    spec = load_spec()
    _check_sections(settings, spec)
    client, _ = build_client(settings, open_store(settings))

    # The tool surface is the verbatim output of the generator — nothing added,
    # nothing edited afterwards.
    return FastMCP.from_openapi(
        spec,
        client=cast("Any", client),
        name="Freebox OS",
        route_maps=_route_maps(settings),
        validate_output=False,
        allow_path_slashes=True,
    )
