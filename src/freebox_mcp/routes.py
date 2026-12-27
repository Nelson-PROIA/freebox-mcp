"""What the documented paths tell about a call, before it is sent and after it is answered.

Before: an identifier must not turn one command into another. The box decodes a path before it
decides which command it is, and it follows ``..``. Given as the identifier of a download,
``35/erase`` would turn "remove it from the list" into "erase its files", and ``../../wifi/bss``
given to a file tool would read the Wi-Fi password. That matters to anyone who hides some tools
or asks to approve them.

Slashes cannot simply be refused: files are named by their path in base64, whose alphabet has
one, and trackers by their address. They are accepted only where no documented command lies
deeper.

After: an empty list. The box leaves it out of its answer, and only the documentation tells that
"success" then means "nothing here".
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote


class Routes:
    """The documented paths, e.g. ``/downloads/{id}/erase``, with the commands of each."""

    def __init__(self, paths: Mapping[str, Mapping[str, Any]]):
        self._routes = [_segments(path) for path in paths]
        self._lists = [_segments(path) for path in paths if _reads_a_list(paths[path])]

    def accept(self, sent: str) -> bool:
        """Tell whether a path, encoded as it is sent, can only reach the command it was made for."""
        received = _segments(_decoded(sent))
        if any(segment in (".", "..") for segment in received):
            return False
        for position, segment in enumerate(_segments(sent)):
            if "/" in _decoded(segment):
                return not any(
                    len(route) > position + 1 and _leads_to(route, received[: position + 1])
                    for route in self._routes
                )
        return True

    def reads_a_list(self, sent: str) -> bool:
        """Tell whether reading this path is documented to answer with a list."""
        received = _segments(sent)
        reached = [
            route
            for route in self._routes
            if len(route) == len(received) and _leads_to(route, received)
        ]
        return min(reached, key=_identifiers, default=None) in self._lists


def _reads_a_list(commands: Mapping[str, Any]) -> bool:
    answer = commands.get("get", {}).get("responses", {}).get("200", {}).get("content", {})
    return answer.get("application/json", {}).get("schema", {}).get("type") == "array"


def _identifiers(route: list[str]) -> int:
    return sum(segment.startswith("{") for segment in route)


def _segments(path: str) -> list[str]:
    return path.strip("/").split("/")


def _decoded(text: str) -> str:
    """Undo every layer of encoding, because a server may undo more than one."""
    while (expanded := unquote(text)) != text:
        text = expanded
    return text.replace("\\", "/")


def _leads_to(route: list[str], start: list[str]) -> bool:
    return all(
        known.startswith("{") or known == given for known, given in zip(route, start, strict=False)
    )
