"""Freebox discovery: ask the box who it is, over HTTPS, at its local address.

Free documents ``https://mafreebox.freebox.fr`` for local use and asks every application to use
HTTPS. The certificate of each box covers that name, so the connection is verified without
remote access, a public name or the internet. There is deliberately no fallback to plain HTTP:
the session token would leave in clear exactly when something interferes with the connection.
"""

from __future__ import annotations

import logging
import ssl
from dataclasses import dataclass

import httpx

from .auth import FreeboxError
from .config import Settings
from .tls import freebox_ssl_context

log = logging.getLogger("freebox_mcp.discovery")

CONNECT_TIMEOUT = 5.0
UNREACHABLE = (
    "The Freebox did not answer. Check that this computer is on the Freebox's own network, "
    "not a phone hotspot or another Wi-Fi, and that the box has finished starting. "
    "This is not a pairing problem: freebox-mcp looks for the box again on the next call."
)
UNTRUSTED = (
    "Nothing was sent to {address}, because its certificate could not be verified ({reason}). "
    "Either this computer is not on the Freebox's own network, or something is intercepting the "
    "connection."
)


@dataclass(frozen=True)
class Discovery:
    api_domain: str | None
    https_port: int | None
    https_available: bool
    api_base_url: str  # e.g. "/api/"
    api_version: str  # e.g. "16.0"
    box_model_name: str | None
    uid: str | None

    @property
    def api_major(self) -> int:
        try:
            return int(self.api_version.split(".")[0])
        except (ValueError, IndexError):
            return 8

    @property
    def version_prefix(self) -> str:
        return f"v{self.api_major}"

    @property
    def api_path_prefix(self) -> str:
        """e.g. '/api/v16' — prepended to every spec path at request time."""
        base = self.api_base_url.strip("/")
        return f"/{base}/{self.version_prefix}"

    @property
    def public_url(self) -> str | None:
        """Where the box answers from outside, once remote access is on."""
        if not (self.api_domain and self.https_port and self.https_available):
            return None
        return f"https://{self.api_domain}:{self.https_port}"


@dataclass(frozen=True)
class Endpoint:
    """The box that answered, and the address it answered at (scheme://host[:port])."""

    base_url: str
    discovery: Discovery

    @property
    def secure(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def api_path_prefix(self) -> str:
        return self.discovery.api_path_prefix

    @property
    def api_root(self) -> str:
        return f"{self.base_url}{self.api_path_prefix}"


def box_client(settings: Settings, timeout: float) -> httpx.Client:
    """A plain client for the box, which ignores any proxy meant for the internet."""
    return httpx.Client(
        verify=freebox_ssl_context(str(settings.cert_bundle)), timeout=timeout, trust_env=False
    )


def find_box(settings: Settings, client: httpx.Client | None = None) -> Endpoint:
    """Ask the box who it is, at the one address the settings give."""
    with client or box_client(settings, CONNECT_TIMEOUT) as http:
        try:
            data = http.get(f"{settings.base_url}/api_version").json()
            if not isinstance(data, dict):
                raise TypeError("this is not the answer of a Freebox")
        except (httpx.HTTPError, ValueError, TypeError) as error:
            raise connection_problem(error, settings.base_url) from error
    endpoint = Endpoint(
        settings.base_url,
        Discovery(
            api_domain=data.get("api_domain"),
            https_port=data.get("https_port"),
            https_available=bool(data.get("https_available")),
            api_base_url=data.get("api_base_url", "/api/"),
            api_version=data.get("api_version", "8.0"),
            box_model_name=data.get("box_model_name"),
            uid=data.get("uid"),
        ),
    )
    if not endpoint.secure:
        log.warning("Using plain HTTP: the session token crosses the network in clear.")
    return endpoint


def connection_problem(error: BaseException, address: str) -> FreeboxError:
    """What stopped a connection to the box, in words that say what to look at."""
    log.warning("No answer from the Freebox at %s: %r", address, error)
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ssl.SSLCertVerificationError):
            message = UNTRUSTED.format(address=address, reason=cause.verify_message)
            return FreeboxError(message, "untrusted_certificate")
        cause = cause.__cause__ or cause.__context__
    return FreeboxError(UNREACHABLE, "box_unreachable")
