"""The command line: what it sends, and what it says when something is wrong."""

from __future__ import annotations

import json
import ssl

import httpx
import pytest

from freebox_mcp import __main__ as cli
from freebox_mcp import discovery
from freebox_mcp.auth import BoxCredentials, TokenStore
from freebox_mcp.config import Settings

DISCOVERY = {"api_base_url": "/api/", "api_version": "16.1", "uid": "uid-1"}


@pytest.fixture(autouse=True)
def pairings_in_a_temporary_file(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("FREEBOX_CREDENTIAL_STORE", "file")


@pytest.fixture
def scripted_box(box, monkeypatch):
    """Point the command line at the scripted box instead of the network."""
    monkeypatch.setattr(cli, "build_client", lambda settings, store: (box.client(), None))
    return box


class PairingBox:
    """A Freebox somebody confirms on its front panel, as seen by ``authorize``."""

    def __init__(self, monkeypatch, status: str = "granted"):
        self.status = status
        self.failure: Exception | None = None
        self.asked: list[str] = []
        for module in (cli, discovery):
            monkeypatch.setattr(module, "box_client", self.client)

    def client(self, settings, timeout):
        return httpx.Client(transport=httpx.MockTransport(self.reply))

    def reply(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(f"{request.method} {request.url}")
        if self.failure:
            raise self.failure
        if request.url.path == "/api_version":
            return httpx.Response(200, json=DISCOVERY)
        granted = {"app_token": "TOP-SECRET", "track_id": 42, "status": self.status}
        return httpx.Response(200, json={"success": True, "result": granted})


@pytest.fixture
def pairing_box(monkeypatch) -> PairingBox:
    return PairingBox(monkeypatch)


@pytest.mark.parametrize("command", [["discover"], ["authorize"], ["login"]])
def test_without_a_box_every_command_says_so_and_fails(pairing_box, capsys, command):
    pairing_box.failure = httpx.ConnectTimeout("timed out")
    assert cli.main(command) == 1
    assert "The Freebox did not answer" in capsys.readouterr().err


def test_a_refused_call_fails(pairing_box, capsys):
    pairing_box.failure = httpx.ConnectTimeout("timed out")
    assert cli.main(["call", "get_system"]) == 1
    assert "box_unreachable" in capsys.readouterr().out


def test_a_certificate_that_goes_bad_halfway_is_named(pairing_box, monkeypatch, capsys):
    reason = ssl.SSLCertVerificationError(1, "certificate verify failed")
    reason.verify_message = "self-signed certificate"
    failure = httpx.ConnectError("all connection attempts failed")
    failure.__cause__ = reason

    def intercepted(*arguments):
        raise failure

    monkeypatch.setattr(cli, "request_authorization", intercepted)
    assert cli.main(["authorize"]) == 1
    assert "self-signed certificate" in capsys.readouterr().err


def test_a_mistyped_setting_is_one_clear_line(monkeypatch, capsys):
    monkeypatch.setenv("FREEBOX_TRANSPORT", "htps")
    assert cli.main(["discover"]) == 1
    assert "FREEBOX_TRANSPORT must be https or http" in capsys.readouterr().err


def test_pairing_is_encrypted_and_saves_the_token_without_showing_it(pairing_box, capsys):
    assert cli.main(["authorize"]) == 0

    assert pairing_box.asked == [
        "GET https://mafreebox.freebox.fr/api_version",
        "POST https://mafreebox.freebox.fr/api/v16/login/authorize/",
        "GET https://mafreebox.freebox.fr/api/v16/login/authorize/42",
    ]
    saved = TokenStore(Settings().credentials_path).get("uid-1")
    assert saved == BoxCredentials("freebox-mcp", "TOP-SECRET", track_id=42)
    output = capsys.readouterr()
    assert "TOP-SECRET" not in output.out + output.err


def test_pairing_over_plain_http_warns_about_the_token(pairing_box, monkeypatch, capsys):
    monkeypatch.setenv("FREEBOX_TRANSPORT", "http")
    assert cli.main(["authorize"]) == 0
    assert "anyone on this network can read it" in capsys.readouterr().err


def test_nobody_walks_to_the_box_for_a_pairing_that_cannot_be_saved(pairing_box, tmp_path, capsys):
    (tmp_path / "freebox-mcp").write_text("a file where the folder should go")
    assert cli.main(["authorize"]) == 1
    assert "credentials.json" in capsys.readouterr().err
    assert pairing_box.asked == ["GET https://mafreebox.freebox.fr/api_version"]


def test_a_refused_pairing_fails(pairing_box, capsys):
    pairing_box.status = "denied"
    assert cli.main(["authorize"]) == 1
    assert "denied" in capsys.readouterr().err
    assert TokenStore(Settings().credentials_path).uids() == []


@pytest.mark.parametrize("mistake", [["{name: 1}"], ["-p", "path"]])
def test_a_mistyped_argument_is_one_clear_line(scripted_box, capsys, mistake):
    with pytest.raises(SystemExit):
        cli.main(["call", "get_fs_info_path", *mistake])
    message = capsys.readouterr().err.splitlines()[-1]
    assert "not valid JSON" in message or "'path' does not look like name=value" in message
    assert scripted_box.requests == []


def test_a_call_uses_the_encoding_the_documentation_shows(scripted_box, capsys):
    assert cli.main(["call", "post_downloads_add", '{"download_url": "http://a/b c"}']) == 0
    assert cli.main(["call", "post_rrd", '{"db": "temp"}']) == 0

    form, json_body = scripted_box.requests
    assert form.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert form.content == b"download_url=http%3A%2F%2Fa%2Fb+c"
    assert json.loads(json_body.content) == {"db": "temp"}


def test_a_call_encodes_an_identifier_with_slashes(scripted_box):
    assert cli.main(["call", "get_fs_info_path", "-p", "path=L0Rpc3F/ZSs="]) == 0
    assert scripted_box.requests[0].url.raw_path == b"/api/v16/fs/info/L0Rpc3F%2FZSs%3D"
