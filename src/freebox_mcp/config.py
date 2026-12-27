"""Runtime configuration, loaded from the environment with safe defaults."""

from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path

from . import __version__
from .auth import FreeboxError

LOCAL_ADDRESS = "mafreebox.freebox.fr"
CERT_BUNDLE = Path(__file__).resolve().parent / "certs" / "freebox_rootca.pem"


def _default_credentials_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return Path(base) / "freebox-mcp" / "credentials.json"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _choice(name: str, default: str) -> str:
    return os.environ.get(name, "").strip().lower() or default


def _seconds(name: str, default: float) -> float:
    try:
        seconds = float(os.environ.get(name, "").strip() or default)
    except ValueError:
        seconds = 0
    if not 0 < seconds < float("inf"):
        raise FreeboxError(f"{name} must be a number of seconds above 0.", "invalid_setting")
    return seconds


def _names(name: str) -> tuple[str, ...]:
    listed = os.environ.get(name, "").lower().split(",")
    return tuple(item.strip() for item in listed if item.strip())


@dataclass(frozen=True)
class Settings:
    """Everything the environment can change.

    ``transport`` is ``https``, or ``http`` to give up encryption on purpose, which nothing else
    does. ``auto`` is still accepted and means ``https``: it used to fall back to plain HTTP.
    ``base_url_override`` is another address for the box, such as the public one to use it from
    outside.

    ``include_sections`` and ``exclude_sections`` narrow the tools to some API sections, which
    keeps the list manageable for a model when only a few areas matter.

    ``show_secrets`` turns off the hiding of passwords in tool results. ``credential_store``
    is where the pairing with the box is kept: ``auto`` (the macOS Keychain on a Mac, the
    0600 file elsewhere), ``keychain`` or ``file``.
    """

    # Identity shown in the Freebox "authorized apps" list.
    app_id: str = field(default_factory=lambda: os.environ.get("FREEBOX_APP_ID", "freebox-mcp"))
    app_name: str = field(default_factory=lambda: os.environ.get("FREEBOX_APP_NAME", "Freebox MCP"))
    app_version: str = field(
        default_factory=lambda: os.environ.get("FREEBOX_APP_VERSION", __version__)
    )
    device_name: str = field(
        default_factory=lambda: os.environ.get("FREEBOX_DEVICE_NAME") or socket.gethostname()
    )

    transport: str = field(default_factory=lambda: _choice("FREEBOX_TRANSPORT", "https"))
    base_url_override: str | None = field(
        default_factory=lambda: os.environ.get("FREEBOX_API_BASE_URL", "").strip() or None
    )
    request_timeout: float = field(default_factory=lambda: _seconds("FREEBOX_REQUEST_TIMEOUT", 20))

    include_sections: tuple[str, ...] = field(default_factory=lambda: _names("FREEBOX_SECTIONS"))
    exclude_sections: tuple[str, ...] = field(
        default_factory=lambda: _names("FREEBOX_EXCLUDE_SECTIONS")
    )

    show_secrets: bool = field(default_factory=lambda: _flag("FREEBOX_SHOW_SECRETS"))
    credential_store: str = field(
        default_factory=lambda: _choice("FREEBOX_CREDENTIAL_STORE", "auto")
    )
    credentials_path: Path = field(default_factory=_default_credentials_path)
    cert_bundle: Path = CERT_BUNDLE

    def __post_init__(self) -> None:
        """Refuse a setting that would otherwise be ignored without a word."""
        problem = None
        if self.include_sections and self.exclude_sections:
            problem = "Set either FREEBOX_SECTIONS or FREEBOX_EXCLUDE_SECTIONS, not both."
        elif self.credential_store not in ("auto", "keychain", "file"):
            problem = "FREEBOX_CREDENTIAL_STORE must be auto, keychain or file."
        elif self.transport not in ("https", "http", "auto"):
            problem = "FREEBOX_TRANSPORT must be https or http."
        elif not re.fullmatch(r"https?://[^/\s]+", self.base_url):
            problem = (
                "FREEBOX_API_BASE_URL must look like https://example.fbxos.fr:55688, with nothing "
                "after the port."
            )
        elif self.base_url.startswith("http:") and self.transport != "http":
            problem = (
                "FREEBOX_API_BASE_URL gives up encryption with http://. Use https://, or set "
                "FREEBOX_TRANSPORT=http as well if that is really what you want."
            )
        if problem:
            raise FreeboxError(problem, "invalid_setting")

    @property
    def base_url(self) -> str:
        """Where the box is: the address given, or the local one every Freebox answers at."""
        if self.base_url_override:
            return self.base_url_override.rstrip("/")
        return f"{'http' if self.transport == 'http' else 'https'}://{LOCAL_ADDRESS}"


def load_settings() -> Settings:
    return Settings()
