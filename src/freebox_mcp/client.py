"""The authenticated httpx client that FastMCP drives.

The transport finds the box, opens the session and speaks the Freebox protocol on behalf of
every generated tool:

* it looks for the box on the first call, and again whenever a call fails, so a server started
  while the box was rebooting or on another network recovers by itself;
* it sends each spec-relative request under ``/api/v{major}`` with the ``X-Fbx-App-Auth``
  session header, and opens a new session once on ``auth_required``;
* it sends a call again only when that cannot carry it out twice;
* once the computer has moved to the network of another Freebox, it refuses the first call, and
  then every change until something has been read there;
* it refuses an identifier that would make the box run another command than the one asked for;
* it unwraps the Freebox ``APIResponse`` envelope, so a tool returns ``result`` and a failure
  reads as one clear error;
* it hides passwords in results and refuses to send a hidden value back.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass

import anyio
import anyio.to_thread
import httpx

from .auth import FreeboxError, Session, open_session
from .config import Settings
from .credentials import CredentialStore
from .discovery import CONNECT_TIMEOUT, Endpoint, connection_problem, find_box
from .redaction import carries_placeholder, hide_private_keys, hide_secrets
from .routes import Routes
from .spec import load_spec
from .tls import freebox_ssl_context

log = logging.getLogger("freebox_mcp.client")

NOT_PAIRED = (
    "freebox-mcp is not paired with this Freebox yet. Run `freebox-mcp authorize`, then "
    "confirm on the front panel of the box."
)
PAIRED_ELSEWHERE = (
    "The saved pairing belongs to another Freebox. Run `freebox-mcp authorize` to pair with "
    "this one, then confirm on the front panel of the box."
)
PAIRING_REFUSED = (
    "The Freebox does not accept this pairing any more. It was probably removed in Freebox OS. "
    "Run `freebox-mcp authorize`, then confirm on the front panel of the box."
)
ANOTHER_FREEBOX = (
    "Nothing was changed: this computer is now on the network of another Freebox than for the "
    "previous calls, where the same identifier means something else. Read the state of this one "
    "first. Until then, every change is refused."
)
INTERRUPTED = (
    "The Freebox stopped answering in the middle of this call, so it may or may not have been "
    "carried out. Read the current state before trying again."
)
TOO_SLOW = (
    "The Freebox took too long to answer. A disk that has to wake up can cause this: try again "
    "in a moment."
)
HIDDEN_VALUE_SENT = (
    "Nothing was sent to the Freebox: one of the values is a hidden password placeholder, and "
    "saving it would replace the real password. Leave that field out to keep the current value, "
    "or send the new value itself."
)
MISLEADING_IDENTIFIER = (
    "Nothing was sent to the Freebox: with these slashes or dots, the identifier would reach "
    "another command than this one. Use the identifier exactly as the box lists it."
)

STATUS_BY_ERROR = {
    "hidden_value_sent": 400,
    "misleading_identifier": 400,
    "not_registered": 401,
    "invalid_token": 401,
    "untrusted_certificate": 502,
    "box_unreachable": 503,
    "keychain_unavailable": 503,
    "box_too_slow": 504,
}
NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


@dataclass(frozen=True)
class Link:
    """The box as found on the network, and the session open on it."""

    endpoint: Endpoint
    session: Session


class BoxConnection:
    """Finds the box when a call needs it, and keeps one API session open on it."""

    def __init__(
        self,
        settings: Settings,
        store: CredentialStore,
        http: httpx.AsyncClient,
        discover: Callable[[Settings], Endpoint] = find_box,
    ):
        self._settings = settings
        self._store = store
        self._http = http
        self._discover = discover
        self._lock = anyio.Lock()
        self._link: Link | None = None
        self._last_box: str | None = None
        self._last_failure: FreeboxError | None = None
        self._unread = False

    async def link_for(self, method: str) -> Link:
        """The link for one call, unless it would change a Freebox that nobody has read yet.

        An assistant can ask for several changes at once, long before it reads that the first
        one was refused.
        """
        link = await self.link()
        if self._unread and method != "GET":
            raise FreeboxError(ANOTHER_FREEBOX, "another_freebox")
        return link

    def answered(self, method: str) -> None:
        """Note that the box has answered a call, which lets changes through after a read."""
        if method == "GET":
            self._unread = False

    async def link(self) -> Link:
        """The box and its session, opened by one call at a time and shared by all of them.

        The calls that were waiting share a failure too, so ten calls on another network fail
        together instead of one after the other.
        """
        if self._link:
            return self._link
        earlier_failure = self._last_failure
        async with self._lock:
            if self._link:
                return self._link
            if self._last_failure and self._last_failure is not earlier_failure:
                raise self._last_failure
            try:
                self._link = await self._open()
            except FreeboxError as failure:
                self._last_failure = failure
                raise
            return self._link

    def forget(self, link: Link) -> None:
        """Start over on the next call, unless another call already did."""
        if self._link is link:
            self._link = None

    async def _open(self) -> Link:
        """Find the box, read its pairing and open a session.

        Nothing is kept from one time to the next, so a pairing that was just made or a Keychain
        that was just unlocked is seen without a restart.
        """
        endpoint = await anyio.to_thread.run_sync(
            self._discover, self._settings, abandon_on_cancel=True
        )
        box = endpoint.discovery.uid
        credentials = await anyio.to_thread.run_sync(self._store.get, box, abandon_on_cancel=True)
        if credentials is None:
            paired = await anyio.to_thread.run_sync(self._store.has_any, abandon_on_cancel=True)
            raise FreeboxError(PAIRED_ELSEWHERE if paired else NOT_PAIRED, "not_registered")
        previous_box, self._last_box = self._last_box, box
        if previous_box not in (None, box):
            self._unread = True
            raise FreeboxError(ANOTHER_FREEBOX, "another_freebox")
        try:
            session = await open_session(
                self._http, endpoint.api_root, credentials.app_id, credentials.app_token
            )
        except (httpx.RequestError, ValueError) as error:
            raise connection_problem(error, endpoint.base_url) from error
        except FreeboxError as refusal:
            if refusal.error_code == "invalid_token":
                raise FreeboxError(PAIRING_REFUSED, "invalid_token") from refusal
            raise
        log.debug("opened Freebox session (permissions: %s)", sorted(session.permissions))
        return Link(endpoint, session)


class FreeboxTransport(httpx.AsyncBaseTransport):
    """Sends spec-relative requests to the box and turns every reply into plain JSON."""

    def __init__(
        self,
        inner: httpx.AsyncBaseTransport,
        connection: BoxConnection,
        routes: Routes,
        show_secrets: bool = False,
    ):
        self._inner = inner
        self._connection = connection
        self._routes = routes
        self._show_secrets = show_secrets

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            if carries_placeholder(await request.aread()):
                raise FreeboxError(HIDDEN_VALUE_SENT, "hidden_value_sent")
            if not self._routes.accept(_path(request)):
                raise FreeboxError(MISLEADING_IDENTIFIER, "misleading_identifier")
            response = await self._exchange(request)
            self._connection.answered(request.method)
            return self._unwrap(response, request)
        except FreeboxError as error:
            status = STATUS_BY_ERROR.get(error.error_code or "", 409)
            details = {"error_code": error.error_code, "msg": str(error)}
            return _json_response(status, {"freebox_error": True, **details}, request)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def _exchange(self, request: httpx.Request) -> httpx.Response:
        """Send the call, and once more to wherever the box is now if that is safe.

        It is safe when the box never received the call, when it refused it for lack of a
        session, or when the call only reads. A read that timed out would only time out again.
        """
        link = await self._connection.link_for(request.method)
        try:
            response = await self._send(request, link)
            if _error_code(response) != "auth_required":
                return response
        except httpx.RequestError as error:
            only_reads = request.method == "GET" and not isinstance(error, httpx.ReadTimeout)
            if not only_reads and not isinstance(error, NEVER_SENT):
                raise self._unanswered(request, link, error) from error
            log.info("Lost the Freebox at %s, looking for it again.", link.endpoint.base_url)
        self._connection.forget(link)
        link = await self._connection.link_for(request.method)
        try:
            return await self._send(request, link)
        except httpx.RequestError as error:
            raise self._unanswered(request, link, error) from error

    def _unanswered(
        self, request: httpx.Request, link: Link, error: httpx.RequestError
    ) -> FreeboxError:
        """What to tell about a call that got no answer. The next one looks for the box again."""
        self._connection.forget(link)
        problem = connection_problem(error, link.endpoint.base_url)
        if isinstance(error, NEVER_SENT):
            return problem
        if request.method != "GET":
            return FreeboxError(INTERRUPTED, "box_unreachable")
        if isinstance(error, httpx.ReadTimeout):
            return FreeboxError(TOO_SLOW, "box_too_slow")
        return problem

    async def _send(self, request: httpx.Request, link: Link) -> httpx.Response:
        prefix = link.endpoint.api_path_prefix.encode()
        headers = [
            (name, value)
            for name, value in request.headers.raw
            if name.lower() not in (b"host", b"content-length", b"transfer-encoding")
        ]
        headers.append((b"X-Fbx-App-Auth", link.session.session_token.encode()))
        addressed = httpx.Request(
            request.method,
            httpx.URL(link.endpoint.base_url).copy_with(raw_path=prefix + request.url.raw_path),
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
            return response if self._show_secrets else _without_private_keys(response)
        if not self._show_secrets:
            body = hide_secrets(body)
        if body["success"]:
            result = body.get("result")
            if result is None:
                empty_list = request.method == "GET" and self._routes.reads_a_list(_path(request))
                result = [] if empty_list else {"success": True}
            return _json_response(200, result, request)
        details = {name: value for name, value in body.items() if name not in ("success", "uid")}
        details["msg"] = body.get("msg") or "Freebox API error"
        return _json_response(409, {"freebox_error": True, **details}, request)


def _path(request: httpx.Request) -> str:
    """The path of a call, encoded as it is sent."""
    return request.url.raw_path.decode().partition("?")[0]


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


def _without_private_keys(response: httpx.Response) -> httpx.Response:
    """The same reply, unless it is a file with a private key in it, such as a VPN profile."""
    content = hide_private_keys(response.content)
    if content == response.content:
        return response
    kind = response.headers.get("content-type", "text/plain")
    return httpx.Response(response.status_code, headers={"content-type": kind}, content=content)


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
    timeout = httpx.Timeout(settings.request_timeout, connect=CONNECT_TIMEOUT)
    inner = httpx.AsyncHTTPTransport(verify=freebox_ssl_context(str(settings.cert_bundle)))
    http = httpx.AsyncClient(transport=inner, timeout=timeout)
    connection = BoxConnection(settings, store, http)
    client = httpx.AsyncClient(
        base_url=settings.base_url,
        transport=FreeboxTransport(
            inner, connection, Routes(load_spec()["paths"]), settings.show_secrets
        ),
        timeout=timeout,
    )
    return client, connection
