"""A scripted Freebox for the transport tests: it answers like the box, without a network."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import httpx

from freebox_mcp.auth import BoxCredentials, TokenStore
from freebox_mcp.client import BoxConnection, FreeboxTransport
from freebox_mcp.config import Settings
from freebox_mcp.credentials import CredentialStore
from freebox_mcp.discovery import Discovery, Endpoint
from freebox_mcp.routes import Routes
from freebox_mcp.spec import load_spec


def endpoint(base_url: str = "https://box", uid: str = "uid-1") -> Endpoint:
    discovery = Discovery(
        api_domain="box.fbxos.fr",
        https_port=55688,
        https_available=True,
        api_base_url="/api/",
        api_version="16.1",
        box_model_name="Freebox Server",
        uid=uid,
    )
    return Endpoint(base_url, discovery)


class FakeBox:
    """A scripted Freebox: plays the login handshake and hands every other call to ``reply``."""

    def __init__(self, tmp_path: Path, paired: bool = True):
        self.requests: list[httpx.Request] = []
        self.sessions_opened = 0
        self.login_refusal: str | None = None
        self.found_at: list[Endpoint | Exception] = [endpoint()]
        self.searches = 0
        self.reply: Callable[[httpx.Request], httpx.Response] = lambda request: httpx.Response(
            200, json={"success": True, "result": {"path": request.url.path}}
        )
        self.store = CredentialStore(TokenStore(tmp_path / "credentials.json"), None)
        if paired:
            self.store.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="APPTOKEN"))

    def discover(self, settings: Settings) -> Endpoint:
        self.searches += 1
        found = self.found_at[min(self.searches, len(self.found_at)) - 1]
        if isinstance(found, Exception):
            raise found
        return found

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v16/login/":
            return httpx.Response(200, json={"success": True, "result": {"challenge": "chA"}})
        if request.url.path == "/api/v16/login/session/":
            if self.login_refusal:
                refusal = {"success": False, "error_code": self.login_refusal, "msg": "Refus"}
                return httpx.Response(200, json=refusal)
            self.sessions_opened += 1
            token = f"session-{self.sessions_opened}"
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "result": {"session_token": token, "permissions": {"settings": True}},
                },
            )
        self.requests.append(request)
        return self.reply(request)

    def client(self, show_secrets: bool = False) -> httpx.AsyncClient:
        inner = httpx.MockTransport(self.handle)
        connection = BoxConnection(
            Settings(), self.store, httpx.AsyncClient(transport=inner), self.discover
        )
        return httpx.AsyncClient(
            base_url=Settings().base_url,
            transport=FreeboxTransport(
                inner, connection, Routes(load_spec()["paths"]), show_secrets
            ),
        )
