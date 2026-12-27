"""Keep passwords out of tool results, and out of writes that would save them back.

Tool results are read by a language model and end up in transcripts, so credential fields
such as a Wi-Fi key are replaced by a placeholder unless ``FREEBOX_SHOW_SECRETS`` is set.
A model may then copy an object it has just read and send it back. Saving the placeholder
would replace the real password, so a request that carries it is refused, even when the model
changed the capitals or the punctuation around it.

Fields are recognized by name, never by endpoint. Only text values are hidden: flags such
as ``password_set`` say something useful and give nothing away. A VPN profile is a text file with
its keys in the middle: they are recognized by the lines around them, or by their own line in a
WireGuard profile.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote_plus

MARK = "hidden by freebox-mcp"
PLACEHOLDER = f"<{MARK}: set FREEBOX_SHOW_SECRETS=1 to show it>"

_SECRET_NAME = re.compile(
    r"^(key|psk|secret|passphrase|(.*_)?password|(.*_)?private_key|(.*_)?preshared_key)$",
    re.IGNORECASE,
)
_PRIVATE_KEY = re.compile(
    rb"-----BEGIN (?P<kind>(?![^-]*PUBLIC)[^-]*\bKEY\b[^-]*)-----.*?-----END (?P=kind)-----",
    re.IGNORECASE | re.DOTALL,
)
_WIREGUARD_KEY = re.compile(
    rb"^([ \t]*(?:PrivateKey|PresharedKey)[ \t]*=[ \t]*)[^\s#]+", re.IGNORECASE | re.MULTILINE
)


def hide_private_keys(content: bytes) -> bytes:
    """Return a file with every private or shared key replaced by the placeholder."""
    content = _PRIVATE_KEY.sub(PLACEHOLDER.encode(), content)
    return _WIREGUARD_KEY.sub(rb"\1" + PLACEHOLDER.encode(), content)


def hide_secrets(node: Any) -> Any:
    """Return a copy of a JSON value with every credential field replaced by the placeholder."""
    if isinstance(node, dict):
        return {
            name: PLACEHOLDER
            if isinstance(value, str) and value and _SECRET_NAME.match(name)
            else hide_secrets(value)
            for name, value in node.items()
        }
    if isinstance(node, list):
        return [hide_secrets(item) for item in node]
    if isinstance(node, str) and ("-----BEGIN" in node or "\n" in node):
        content = node.encode("utf-8", "surrogatepass")
        return hide_private_keys(content).decode("utf-8", "surrogatepass")
    return node


def carries_placeholder(content: bytes) -> bool:
    """Tell whether a JSON or form body sends a hidden value back to the box."""
    text = content.decode("utf-8", "replace").lower()
    return MARK in text or MARK in unquote_plus(text)
