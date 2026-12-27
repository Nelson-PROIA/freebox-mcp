"""Keep an identifier from turning one command into another.

The box decodes a path before it decides which command it is, and it follows ``..``. Given as
the identifier of a download, ``35/erase`` would turn "remove it from the list" into "erase its
files", and ``../../wifi/bss`` given to a file tool would read the Wi-Fi password. That matters
to anyone who hides some tools or asks to approve them.

Slashes cannot simply be refused: files are named by their path in base64, whose alphabet has
one, and trackers by their address. They are accepted only where no documented command lies
deeper.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import unquote


class Routes:
    """The documented paths, e.g. ``/downloads/{id}/erase``."""

    def __init__(self, paths: Iterable[str] = ()):
        self._routes = [_segments(path) for path in paths]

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
