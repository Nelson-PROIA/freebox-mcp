"""Transport behaviour: finding the box, sessions, the envelope, errors and hidden values."""

from __future__ import annotations

import httpx

from freebox_mcp.auth import BoxCredentials, FreeboxError
from freebox_mcp.discovery import UNREACHABLE
from freebox_mcp.redaction import PLACEHOLDER
from tests.fake_box import FakeBox, endpoint


def _raise(error: Exception):
    def reply(request: httpx.Request) -> httpx.Response:
        raise error

    return reply


async def test_a_call_goes_to_the_box_with_prefix_session_and_host(box):
    async with box.client() as client:
        response = await client.get("/wifi/config/", params={"a": "1"})

    assert response.json() == {"path": "/api/v16/wifi/config/"}
    sent = box.requests[0]
    assert str(sent.url) == "http://box/api/v16/wifi/config/?a=1"
    assert sent.headers["X-Fbx-App-Auth"] == "session-1"
    assert sent.headers["Host"] == "box"


async def test_encoded_path_parameters_reach_the_box_unchanged(box):
    async with box.client() as client:
        await client.put(
            "/downloads/35/trackers/udp%3A%2F%2Ftracker%3A80", json={"is_enabled": True}
        )

    sent = box.requests[0]
    assert sent.url.raw_path == b"/api/v16/downloads/35/trackers/udp%3A%2F%2Ftracker%3A80"
    assert sent.headers["Content-Type"] == "application/json"
    assert sent.content == b'{"is_enabled":true}'


async def test_error_envelope_becomes_a_clear_error(box):
    box.reply = lambda request: httpx.Response(
        200, json={"success": False, "error_code": "noent", "msg": "no such entry"}
    )
    async with box.client() as client:
        response = await client.get("/fw/redir/9")

    assert response.status_code == 409
    assert response.json() == {
        "freebox_error": True,
        "error_code": "noent",
        "msg": "no such entry",
    }


async def test_file_downloads_pass_through(box):
    box.reply = lambda request: httpx.Response(
        200, content=b"BINARYDATA", headers={"content-type": "application/octet-stream"}
    )
    async with box.client() as client:
        response = await client.get("/dl/abc")

    assert response.content == b"BINARYDATA"


async def test_an_expired_session_is_renewed_once(box):
    def reply(request: httpx.Request) -> httpx.Response:
        if request.headers["X-Fbx-App-Auth"] == "session-1":
            return httpx.Response(200, json={"success": False, "error_code": "auth_required"})
        return httpx.Response(200, json={"success": True, "result": {"ok": 1}})

    box.reply = reply
    async with box.client() as client:
        response = await client.get("/system/")

    assert response.json() == {"ok": 1}
    assert box.sessions_opened == 2
    assert len(box.requests) == 2


async def test_a_server_started_while_the_box_is_away_recovers(box):
    box.found_at = [FreeboxError(UNREACHABLE, "box_unreachable"), endpoint()]
    async with box.client() as client:
        first = await client.get("/system/")
        second = await client.get("/system/")

    assert first.status_code == 503
    assert first.json()["error_code"] == "box_unreachable"
    assert "not a pairing problem" in first.json()["msg"]
    assert second.status_code == 200
    assert box.searches == 2


async def test_the_box_is_found_again_at_its_new_address(box):
    box.found_at = [endpoint("https://old.fbxos.fr:55688"), endpoint("http://box")]

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.host == "old.fbxos.fr":
            raise httpx.ConnectError("connection refused")
        return httpx.Response(200, json={"success": True, "result": {"host": request.url.host}})

    box.reply = reply
    async with box.client() as client:
        response = await client.post("/system/reboot/")

    assert response.json() == {"host": "box"}
    assert box.searches == 2


async def test_a_read_is_sent_again_after_a_dropped_connection(box):
    answers = iter([_raise(httpx.RemoteProtocolError("server disconnected"))])
    healthy = box.reply
    box.reply = lambda request: next(answers, healthy)(request)
    async with box.client() as client:
        response = await client.get("/system/")

    assert response.status_code == 200
    assert len(box.requests) == 2


async def test_an_interrupted_write_is_never_sent_twice(box):
    box.reply = _raise(httpx.ReadTimeout("timed out"))
    async with box.client() as client:
        response = await client.put("/wifi/config/", json={"enabled": False})

    assert response.status_code == 503
    assert "may or may not have been carried out" in response.json()["msg"]
    assert len(box.requests) == 1


async def test_a_box_that_never_paired_says_how_to_pair(tmp_path):
    unpaired = FakeBox(tmp_path, paired=False)
    async with unpaired.client() as client:
        response = await client.get("/system/")

    assert response.status_code == 401
    assert response.json()["error_code"] == "not_registered"
    assert "freebox-mcp authorize" in response.json()["msg"]


async def test_a_pairing_for_another_box_is_named_as_such(tmp_path):
    other = FakeBox(tmp_path, paired=False)
    other.store.file.set("uid-2", BoxCredentials(app_id="freebox-mcp", app_token="OTHER"))
    async with other.client() as client:
        response = await client.get("/system/")

    assert "another Freebox" in response.json()["msg"]


async def test_passwords_are_hidden_unless_asked_for(box):
    config = {"key": "wifi-secret", "key_index": 1, "logon_password": "", "nested": [{"psk": "x"}]}
    box.reply = lambda request: httpx.Response(200, json={"success": True, "result": config})
    async with box.client() as client:
        hidden = (await client.get("/wifi/bss/")).json()
    async with box.client(show_secrets=True) as client:
        shown = (await client.get("/wifi/bss/")).json()

    assert hidden == {
        "key": PLACEHOLDER,
        "key_index": 1,
        "logon_password": "",
        "nested": [{"psk": PLACEHOLDER}],
    }
    assert "FREEBOX_SHOW_SECRETS=1" in PLACEHOLDER
    assert shown == config


async def test_a_hidden_value_is_never_saved_back(box):
    async with box.client() as client:
        as_json = await client.put("/wifi/bss/0", json={"config": {"key": PLACEHOLDER}})
        as_form = await client.post("/downloads/add", data={"password": PLACEHOLDER})

    for response in (as_json, as_form):
        assert response.status_code == 400
        assert response.json()["error_code"] == "hidden_value_sent"
    assert box.requests == []
