"""Real connections to a box on this computer: whom the clients trust, and how they get there."""

from __future__ import annotations

import json
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import trustme

from freebox_mcp.auth import BoxCredentials, FreeboxError
from freebox_mcp.client import build_client
from freebox_mcp.config import CERT_BUNDLE, Settings
from freebox_mcp.credentials import open_store
from freebox_mcp.discovery import find_box
from freebox_mcp.tls import freebox_ssl_context
from tests.fake_box import endpoint

ANSWER = {
    "uid": "uid-1",
    "success": True,
    "result": {"challenge": "chA", "session_token": "session-1"},
}


class Answers(BaseHTTPRequestHandler):
    """Gives the same answer to everything, enough to be found and to open a session."""

    def do_GET(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps(ANSWER).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *arguments) -> None:
        pass


@pytest.fixture
def authority() -> trustme.CA:
    return trustme.CA()


@pytest.fixture
def port(authority) -> Iterator[int]:
    """A box on this computer, with a certificate for ``127.0.0.1`` signed by the authority."""
    server = HTTPServer(("127.0.0.1", 0), Answers)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    authority.issue_cert("127.0.0.1").configure_cert(context)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


@pytest.fixture
def trusting(authority, tmp_path, monkeypatch):
    """Settings for an address, trusting the authority of these tests or only Free's."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    roots = tmp_path / "roots.pem"
    authority.cert_pem.write_to_path(str(roots))

    def settings(address: str, bundle=roots) -> Settings:
        return Settings(base_url_override=address, cert_bundle=bundle, credential_store="file")

    return settings


async def open_session_at(settings: Settings) -> str:
    """Open a session with the client that carries every call, without looking for the box."""
    store = open_store(settings)
    store.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="APPTOKEN"))
    client, connection = build_client(settings, store)
    connection._discover = lambda given: endpoint(given.base_url)
    try:
        return (await connection.link()).session.session_token
    finally:
        await client.aclose()


async def test_a_box_is_reached_directly_even_behind_a_proxy(port, trusting, monkeypatch):
    for name in ("HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    settings = trusting(f"https://127.0.0.1:{port}")

    assert find_box(settings).discovery.uid == "uid-1"
    assert await open_session_at(settings) == "session-1"


@pytest.mark.parametrize("case", ["signed by a stranger", "for another name"])
async def test_a_certificate_that_proves_nothing_stops_both_clients(port, trusting, case):
    if case == "signed by a stranger":
        settings = trusting(f"https://127.0.0.1:{port}", CERT_BUNDLE)
    else:
        settings = trusting(f"https://localhost:{port}")

    with pytest.raises(FreeboxError) as found:
        find_box(settings)
    with pytest.raises(FreeboxError) as opened:
        await open_session_at(settings)
    assert {found.value.error_code, opened.value.error_code} == {"untrusted_certificate"}


def test_only_the_bundled_roots_are_trusted_and_not_in_strict_mode():
    context = freebox_ssl_context(str(CERT_BUNDLE))

    assert len(context.get_ca_certs()) == CERT_BUNDLE.read_text().count("BEGIN CERTIFICATE")
    assert context.verify_flags & ssl.VERIFY_X509_STRICT == 0
