"""Finding the box: one address, always verified, and what is said when it fails (no network)."""

from __future__ import annotations

import ssl

import httpx
import pytest

from freebox_mcp.auth import FreeboxError
from freebox_mcp.config import Settings
from freebox_mcp.discovery import Discovery, find_box

ANSWER = {
    "api_domain": "box.fbxos.fr",
    "https_port": 55688,
    "https_available": True,
    "api_base_url": "/api/",
    "api_version": "16.1",
    "box_model_name": "Freebox Server",
    "uid": "uid-1",
}


class Network:
    """Answers every request the same way and remembers where they went."""

    def __init__(self, answer: httpx.Response | Exception):
        self.answer = answer
        self.asked: list[str] = []

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self._reply))

    def _reply(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(str(request.url))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize(
    ("version", "major"), [("16.0", 16), ("8.1", 8), ("garbage", 8)], ids=["16", "8", "unknown"]
)
def test_the_version_of_the_box_picks_the_api(version, major):
    known = Discovery(**{**ANSWER, "api_version": version})
    assert known.api_major == major
    assert known.api_path_prefix == f"/api/v{major}"


@pytest.mark.parametrize(
    ("settings", "address", "secure"),
    [
        ({}, "https://mafreebox.freebox.fr", True),
        ({"transport": "auto"}, "https://mafreebox.freebox.fr", True),
        ({"transport": "http"}, "http://mafreebox.freebox.fr", False),
        ({"base_url_override": "https://box.fbxos.fr:55688/"}, "https://box.fbxos.fr:55688", True),
    ],
)
def test_the_box_is_asked_at_the_one_address_the_settings_give(settings, address, secure):
    network = Network(httpx.Response(200, json=ANSWER))
    found = find_box(Settings(**settings), network.client())

    assert network.asked == [f"{address}/api_version"]
    assert found.api_root == f"{address}/api/v16"
    assert found.secure is secure
    assert found.discovery.public_url == "https://box.fbxos.fr:55688"


def test_a_bad_certificate_is_an_error_and_plain_http_is_never_tried():
    reason = ssl.SSLCertVerificationError(1, "certificate verify failed")
    reason.verify_message = "self-signed certificate"
    failure = httpx.ConnectError("all connection attempts failed")
    failure.__cause__ = reason
    network = Network(failure)

    with pytest.raises(FreeboxError, match="self-signed certificate") as raised:
        find_box(Settings(), network.client())
    assert raised.value.error_code == "untrusted_certificate"
    assert network.asked == ["https://mafreebox.freebox.fr/api_version"]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.ConnectError("connection refused"),
        httpx.Response(200, html="<h1>Welcome to the hotel Wi-Fi</h1>"),
        httpx.Response(200, json=["not", "a", "Freebox"]),
    ],
)
def test_a_box_that_is_not_there_says_so(answer):
    network = Network(answer)
    with pytest.raises(FreeboxError, match="did not answer") as raised:
        find_box(Settings(), network.client())
    assert raised.value.error_code == "box_unreachable"
    assert len(network.asked) == 1
