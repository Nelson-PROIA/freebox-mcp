"""Discovery parsing and transport selection (no network)."""

from __future__ import annotations

import ssl

import httpx
import pytest

from freebox_mcp import discovery
from freebox_mcp.auth import FreeboxError
from freebox_mcp.config import Settings
from freebox_mcp.discovery import Discovery, choose_endpoint, fetch_discovery


def _disc(**kw) -> Discovery:
    base = {
        "api_domain": "abcд.fbxos.fr",
        "https_port": 55688,
        "https_available": True,
        "api_base_url": "/api/",
        "api_version": "16.0",
        "box_model_name": "Freebox Server",
        "uid": "uid",
    }
    base.update(kw)
    return Discovery(**base)


def test_api_major_and_prefix():
    assert _disc(api_version="16.0").api_major == 16
    assert _disc(api_version="8.1").api_major == 8
    assert _disc(api_version="garbage").api_major == 8  # safe fallback
    assert _disc(api_version="16.0").api_path_prefix == "/api/v16"


def test_choose_endpoint_http_forced():
    settings = Settings(transport="http")
    ep = choose_endpoint(settings, _disc())
    assert ep.base_url == "http://mafreebox.freebox.fr"
    assert ep.secure is False
    assert ep.api_path_prefix == "/api/v16"


def test_choose_endpoint_override():
    settings = Settings(base_url_override="https://box.example:443")
    ep = choose_endpoint(settings, _disc())
    assert ep.base_url == "https://box.example:443"
    assert ep.secure is True


def test_choose_endpoint_https_forced_without_domain_errors():
    settings = Settings(transport="https")
    try:
        choose_endpoint(settings, _disc(api_domain=None, https_port=None))
        raise AssertionError("expected RuntimeError")
    except RuntimeError:
        pass


def _probe_fails_with(monkeypatch, cause: Exception) -> None:
    def get(*args, **kwargs):
        raise httpx.ConnectError("all connection attempts failed") from cause

    monkeypatch.setattr(discovery.httpx, "get", get)


def test_a_bad_certificate_never_falls_back_to_plain_http(monkeypatch):
    failure = ssl.SSLCertVerificationError(1, "certificate verify failed")
    failure.verify_message = "Missing Authority Key Identifier"
    _probe_fails_with(monkeypatch, failure)

    with pytest.raises(FreeboxError, match="FREEBOX_TRANSPORT=http") as raised:
        choose_endpoint(Settings(), _disc())
    assert raised.value.error_code == "untrusted_certificate"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.ConnectTimeout("timed out"),
        httpx.Response(200, html="<h1>Welcome to the hotel Wi-Fi</h1>"),
    ],
)
def test_a_box_that_is_not_there_says_so(answer):
    def reply(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, Exception):
            raise answer
        return answer

    with pytest.raises(FreeboxError, match="did not answer") as raised:
        fetch_discovery(Settings(), httpx.Client(transport=httpx.MockTransport(reply)))
    assert raised.value.error_code == "box_unreachable"


def test_https_that_is_only_unreachable_falls_back_to_lan_http(monkeypatch):
    _probe_fails_with(monkeypatch, ConnectionRefusedError(61, "connection refused"))

    assert choose_endpoint(Settings(), _disc()).base_url == "http://mafreebox.freebox.fr"
