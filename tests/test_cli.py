"""The command line: what it sends, and what it says when something is wrong."""

from __future__ import annotations

import httpx
import pytest

from freebox_mcp import __main__ as cli
from freebox_mcp import discovery


@pytest.fixture
def scripted_box(box, monkeypatch):
    """Point the command line at the scripted box instead of the network."""
    monkeypatch.setattr(cli, "build_client", lambda settings, store: (box.client(), None))
    return box


@pytest.fixture
def no_box(monkeypatch, tmp_path):
    def get(self, url, **options):
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(discovery.httpx.Client, "get", get)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("FREEBOX_CREDENTIAL_STORE", "file")


@pytest.mark.parametrize("command", [["discover"], ["authorize"], ["login"]])
def test_without_a_box_every_command_says_so_and_fails(no_box, capsys, command):
    assert cli.main(command) == 1
    assert "The Freebox did not answer" in capsys.readouterr().err


def test_a_refused_call_fails(no_box, capsys):
    assert cli.main(["call", "get_system"]) == 1
    assert "box_unreachable" in capsys.readouterr().out


def test_a_call_uses_the_encoding_the_documentation_shows(scripted_box, capsys):
    assert cli.main(["call", "post_downloads_add", '{"download_url": "http://a/b c"}']) == 0
    assert cli.main(["call", "post_rrd", '{"db": "temp"}']) == 0

    form, json_body = scripted_box.requests
    assert form.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert form.content == b"download_url=http%3A%2F%2Fa%2Fb+c"
    assert json_body.content == b'{"db":"temp"}'
