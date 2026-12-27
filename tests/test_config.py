"""Settings from the environment."""

from __future__ import annotations

import pytest

from freebox_mcp.auth import FreeboxError
from freebox_mcp.config import Settings


def test_sections_are_parsed_as_a_comma_list(monkeypatch):
    monkeypatch.delenv("FREEBOX_EXCLUDE_SECTIONS", raising=False)
    monkeypatch.setenv("FREEBOX_SECTIONS", "WiFi, lan,")

    assert Settings().include_sections == ("wifi", "lan")


def test_no_scope_variables_expose_every_section(monkeypatch):
    monkeypatch.delenv("FREEBOX_SECTIONS", raising=False)
    monkeypatch.delenv("FREEBOX_EXCLUDE_SECTIONS", raising=False)

    settings = Settings()
    assert settings.include_sections == ()
    assert settings.exclude_sections == ()


def test_include_and_exclude_together_are_rejected(monkeypatch):
    monkeypatch.setenv("FREEBOX_SECTIONS", "wifi")
    monkeypatch.setenv("FREEBOX_EXCLUDE_SECTIONS", "pvr")

    with pytest.raises(FreeboxError, match="not both"):
        Settings()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("FREEBOX_TRANSPORT", "htps"),
        ("FREEBOX_CREDENTIAL_STORE", "keyring"),
        ("FREEBOX_API_BASE_URL", "mafreebox.freebox.fr"),
        ("FREEBOX_API_BASE_URL", "https://mafreebox.freebox.fr/api/v16"),
        ("FREEBOX_API_BASE_URL", "https://"),
        ("FREEBOX_API_BASE_URL", "http://192.168.1.254"),
        ("FREEBOX_REQUEST_TIMEOUT", "soon"),
        ("FREEBOX_REQUEST_TIMEOUT", "0"),
        ("FREEBOX_REQUEST_TIMEOUT", "-1"),
        ("FREEBOX_REQUEST_TIMEOUT", "nan"),
        ("FREEBOX_REQUEST_TIMEOUT", "inf"),
    ],
)
def test_a_mistyped_setting_is_refused_by_name(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(FreeboxError, match=name) as raised:
        Settings()
    assert raised.value.error_code == "invalid_setting"


@pytest.mark.parametrize("transport", [None, "", "auto", "HTTPS"])
def test_plain_http_is_used_only_when_asked_for(monkeypatch, transport):
    if transport is not None:
        monkeypatch.setenv("FREEBOX_TRANSPORT", transport)
    assert Settings().base_url == "https://mafreebox.freebox.fr"

    monkeypatch.setenv("FREEBOX_TRANSPORT", "HTTP")
    assert Settings().base_url == "http://mafreebox.freebox.fr"
    monkeypatch.setenv("FREEBOX_API_BASE_URL", "http://192.168.1.254")
    assert Settings().base_url == "http://192.168.1.254"
