"""The authenticated httpx client that FastMCP drives.

The transport finds the box, opens the session and speaks the Freebox protocol on behalf of
every generated tool:

* it looks for the box on the first call, and again when the box stops answering, so a
  server started while the box was rebooting or on another network recovers by itself;
* it sends each spec-relative request to the address it found, under ``/api/v{major}``, with
  the ``X-Fbx-App-Auth`` session header, and renews the session once on ``auth_required``;
* it unwraps the Freebox ``APIResponse`` envelope, so a tool returns ``result`` and a failure
  reads as one clear error;
* it hides passwords in results and refuses to send a hidden value back.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from .auth import BoxCredentials, FreeboxError, open_session
from .config import Settings
from .credentials import CredentialStore
from .discovery import LAN_URL, Endpoint, choose_endpoint
from .redaction import carries_placeholder, hide_secrets
from .tls import freebox_ssl_context

log = logging.getLogger("freebox_mcp.client")

UNREACHABLE = (
    "The Freebox did not answer. Check that this computer is on the Freebox's own network, "
    "not a phone hotspot or another Wi-Fi, and that the box has finished starting. "
    "freebox-mcp looks for it again on the next call."
)
NOT_PAIRED = (
    "freebox-mcp is not paired with this Freebox yet. Run `freebox-mcp authorize`, then "
    "confirm on the front panel of the box."
)
PAIRED_ELSEWHERE = (
    "The saved pairing belongs to another Freebox. Run `freebox-mcp authorize` to pair with "
    "this one, then confirm on the front panel of the box."
)
INTERRUPTED = (
    "The Freebox stopped answering in the middle of this call, so it may or may not have been "
    "carried out. Read the current state before trying again."
)
HIDDEN_VALUE_SENT = (
    "Nothing was sent to the Freebox: one of the values is a hidden password placeholder, and "
    "saving it would replace the real password. Leave that field out to keep the current value, "
    "or send the new value itself."
)

STATUS_BY_ERROR = {
    "box_unreachable": 503,
    "untrusted_certificate": 502,
    "https_unavailable": 502,
    "hidden_value_sent": 400,
    "not_registered": 401,
}


@dataclass(frozen=True)
class Link:
    """The box as found on the network, and the pairing saved for it, if any."""

    endpoint: Endpoint
    credentials: BoxCredentials | None

    @property
    def api_root(self) -> str:
        return f"{self.endpoint.base_url}{self.endpoint.api_path_prefix}"


class BoxConnection:
    """Finds the box when a call needs it, and keeps one API session open."""

    def __init__(
        self,
        settings: Settings,
        store: CredentialStore,
        http: httpx.AsyncClient,
        discover: Callable[[Settings], Endpoint] = choose_endpoint,
    ):
        self._settings = settings
        self._store = store
        self._http = http
        self._discover = discover
        self._link: Link | None = None
        self._session_token: str | None = None
        self._link_lock = asyncio.Lock()
        self._session_lock = asyncio.Lock()
        self.permissions: dict = {}

    async def link(self) -> Link:
        """The box, looked for on the network unless it is already known."""
        if self._link:
            return self._link
        async with self._link_lock:
            if self._link is None:
                try:
                    endpoint = await asyncio.to_thread(self._discover, self._settings)
                except (httpx.HTTPError, ValueError) as error:
                    raise FreeboxError(UNREACHABLE, "box_unreachable") from error
                credentials = await asyncio.to_thread(self._store.get, endpoint.discovery.uid)
                self._session_token = None
                self._link = Link(endpoint, credentials)
            return self._link

    def forget(self, link: Link) -> None:
        """Look for the box again on the next call, because it stopped answering at this address."""
        if self._link is link:
            self._link = None
            self._session_token = None

    async def session_token(self, link: Link) -> str:
        if self._session_token:
            return self._session_token
        async with self._session_lock:
            if self._session_token:
                return self._session_token
            return await self._open_session(link)

    async def renew_session(self, link: Link, rejected: str | None = None) -> str:
        """Open a new session, unless another call already replaced the rejected one."""
        async with self._session_lock:
            if self._session_token and self._session_token != rejected:
                return self._session_token
            return await self._open_session(link)

    async def _open_session(self, link: Link) -> str:
        if link.credentials is None:
            uid = link.endpoint.discovery.uid
            message = PAIRED_ELSEWHERE if self._store.has_other_boxes(uid) else NOT_PAIRED
            raise FreeboxError(message, "not_registered")
        try:
            session = await open_session(
                self._http, link.api_root, link.credentials.app_id, link.credentials.app_token
            )
        except ValueError as error:
            raise FreeboxError(UNREACHABLE, "box_unreachable") from error
        self._session_token = session.session_token
        self.permissions = session.permissions
        log.debug("opened Freebox session (permissions: %s)", sorted(session.permissions))
        return self._session_token


class FreeboxTransport(httpx.AsyncBaseTransport):
    """Sends spec-relative requests to the box and turns every reply into plain JSON."""

    def __init__(
        self, inner: httpx.AsyncBaseTransport, connection: BoxConnection, show_secrets: bool = False
    ):
        self._inner = inner
        self._connection = connection
        self._show_secrets = show_secrets

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            if carries_placeholder(await request.aread()):
                raise FreeboxError(HIDDEN_VALUE_SENT, "hidden_value_sent")
            return await self._exchange(request)
        except FreeboxError as error:
            status = STATUS_BY_ERROR.get(error.error_code or "", 409)
            return _error(request, status, error.error_code, str(error))

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def _exchange(self, request: httpx.Request) -> httpx.Response:
        """Send the call, and send it once more to wherever the box is now if that is safe.

        It is safe when the first try never reached the box, or when it only reads.
        """
        link = await self._connection.link()
        try:
            return await self._call(request, link)
        except httpx.TransportError as error:
            self._connection.forget(link)
            never_sent = isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout))
            if not never_sent and request.method != "GET":
                raise FreeboxError(INTERRUPTED, "box_unreachable") from error
            log.info("No answer from %s, looking for the box again.", link.endpoint.base_url)
        found = await self._connection.link()
        try:
            return await self._call(request, found)
        except httpx.TransportError as error:
            self._connection.forget(found)
            raise FreeboxError(UNREACHABLE, "box_unreachable") from error

    async def _call(self, request: httpx.Request, link: Link) -> httpx.Response:
        if "/login/" in request.url.path:
            return self._unwrap(await self._send(request, link, None), request)
        token = await self._connection.session_token(link)
        response = await self._send(request, link, token)
        if link.credentials and _error_code(response) == "auth_required":
            token = await self._connection.renew_session(link, rejected=token)
            response = await self._send(request, link, token)
        return self._unwrap(response, request)

    async def _send(self, request: httpx.Request, link: Link, token: str | None) -> httpx.Response:
        prefix = link.endpoint.api_path_prefix.encode()
        raw_path = request.url.raw_path
        if not raw_path.startswith(b"/api/"):
            raw_path = prefix + raw_path
        headers = [
            (name, value)
            for name, value in request.headers.raw
            if name.lower() not in (b"host", b"content-length", b"transfer-encoding")
        ]
        if token:
            headers.append((b"X-Fbx-App-Auth", token.encode()))
        addressed = httpx.Request(
            request.method,
            httpx.URL(link.endpoint.base_url).copy_with(raw_path=raw_path),
            headers=headers,
            content=request.content or None,
            extensions=request.extensions,
        )
        response = await self._inner.handle_async_request(addressed)
        await response.aread()
        return response

    def _unwrap(self, response: httpx.Response, request: httpx.Request) -> httpx.Response:
        body = _envelope(response)
        if body is None:
            return response
        if body["success"]:
            result = body.get("result", {"success": True})
            return _json_response(
                200, result if self._show_secrets else hide_secrets(result), request
            )
        return _error(request, 409, body.get("error_code"), body.get("msg") or "Freebox API error")


def _envelope(response: httpx.Response) -> dict | None:
    """The parsed APIResponse envelope, or None for a file download or any other payload."""
    if "json" not in response.headers.get("content-type", ""):
        return None
    try:
        body = json.loads(response.content)
    except ValueError:
        return None
    return body if isinstance(body, dict) and "success" in body else None


def _error_code(response: httpx.Response) -> str | None:
    body = _envelope(response)
    return body.get("error_code") if body and not body["success"] else None


def _error(
    request: httpx.Request, status: int, error_code: str | None, message: str
) -> httpx.Response:
    payload = {"freebox_error": True, "error_code": error_code, "msg": message}
    return _json_response(status, payload, request)


def _json_response(status: int, data: object, request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        status_code=status,
        headers={"content-type": "application/json"},
        content=json.dumps(data).encode(),
        request=request,
    )


def build_client(
    settings: Settings, store: CredentialStore
) -> tuple[httpx.AsyncClient, BoxConnection]:
    """The client FastMCP calls, and the connection behind it."""
    inner = httpx.AsyncHTTPTransport(
        verify=freebox_ssl_context(str(settings.cert_bundle)), retries=1
    )
    http = httpx.AsyncClient(transport=inner, timeout=settings.request_timeout)
    connection = BoxConnection(settings, store, http)
    client = httpx.AsyncClient(
        base_url=LAN_URL,
        transport=FreeboxTransport(inner, connection, settings.show_secrets),
        timeout=settings.request_timeout,
    )
    return client, connection
