"""Keep passwords out of tool results, and out of writes that would save them back.

Tool results are read by a language model and end up in transcripts, so credential fields
such as a Wi-Fi key are replaced by a placeholder unless ``FREEBOX_SHOW_SECRETS`` is set.
A model may then copy an object it has just read and send it back. Saving the placeholder
would replace the real password, so a request that carries it is refused instead.

Fields are recognized by name, never by endpoint. Only text values are hidden: flags such
as ``password_set`` say something useful and give nothing away.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote_plus

PLACEHOLDER = "<hidden by freebox-mcp: set FREEBOX_SHOW_SECRETS=1 to show it>"

_SECRET_NAME = re.compile(
    r"^(key|psk|secret|passphrase|(.*_)?password|(.*_)?private_key|(.*_)?preshared_key)$",
    re.IGNORECASE,
)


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
    return node


def carries_placeholder(content: bytes) -> bool:
    """Tell whether a JSON or form body sends a hidden value back to the box."""
    if not content:
        return False
    text = content.decode("utf-8", "replace")
    return PLACEHOLDER in text or PLACEHOLDER in unquote_plus(text)
