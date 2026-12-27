"""Transport behaviour: finding the box, sessions, the envelope, errors and hidden values."""

from __future__ import annotations

import asyncio
import json
import threading

import httpx
import pytest

from freebox_mcp.auth import BoxCredentials, FreeboxError
from freebox_mcp.discovery import UNREACHABLE
from freebox_mcp.redaction import PLACEHOLDER
from tests.fake_box import FakeBox, endpoint

AWAY = FreeboxError(UNREACHABLE, "box_unreachable")


def _raise(error: Exception):
    def reply(request: httpx.Request) -> httpx.Response:
        raise error

    return reply


async def test_a_call_goes_to_the_box_with_prefix_session_and_host(box):
    async with box.client() as client:
        response = await client.get("/wifi/config/", params={"a": "1"})

    assert response.json() == {"path": "/api/v16/wifi/config/"}
    sent = box.requests[0]
    assert str(sent.url) == "https://box/api/v16/wifi/config/?a=1"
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
    assert json.loads(sent.content) == {"is_enabled": True}


async def test_an_identifier_that_reaches_another_command_is_not_sent(box):
    async with box.client() as client:
        erased = await client.delete("/downloads/35%2Ferase")
        wandering = await client.get("/fs/info/%2E%2E%2F%2E%2E%2Fwifi%2Fbss", params={"a": "../b"})
        asked_for = await client.delete("/downloads/35/erase")

    for refused in (erased, wandering):
        assert refused.status_code == 400
        assert refused.json()["error_code"] == "misleading_identifier"
    assert asked_for.status_code == 200
    assert len(box.requests) == 1


async def test_a_refusal_keeps_everything_the_box_says(box):
    box.reply = lambda request: httpx.Response(
        200,
        json={
            "success": False,
            "uid": "uid-1",
            "error_code": "insufficient_rights",
            "msg": "no right",
            "missing_right": "settings",
            "refused": {"key": "wifi-secret"},
        },
    )
    async with box.client() as client:
        response = await client.get("/fw/redir/9")

    assert response.status_code == 409
    assert response.json() == {
        "freebox_error": True,
        "error_code": "insufficient_rights",
        "msg": "no right",
        "missing_right": "settings",
        "refused": {"key": PLACEHOLDER},
    }


@pytest.mark.parametrize("answer", [{"success": True}, {"success": True, "result": None}])
async def test_an_empty_list_is_shown_as_one(box, answer):
    """The box says "success" and nothing else when it has nothing to list."""
    box.reply = lambda request: httpx.Response(200, json=answer)
    async with box.client() as client:
        listed = await client.get("/downloads/")
        others = [await client.get("/system/"), await client.post("/downloads/")]

    assert listed.json() == []
    assert [other.json() for other in others] == [{"success": True}] * 2


async def test_file_downloads_pass_through(box):
    box.reply = lambda request: httpx.Response(
        200, content=b"BINARY\xffDATA", headers={"content-type": "application/octet-stream"}
    )
    async with box.client() as client:
        response = await client.get("/dl/abc")

    assert response.content == b"BINARY\xffDATA"


async def test_an_expired_session_is_renewed_once(box):
    def reply(request: httpx.Request) -> httpx.Response:
        if request.headers["X-Fbx-App-Auth"] == "session-1":
            return httpx.Response(200, json={"success": False, "error_code": "auth_required"})
        return httpx.Response(200, json={"success": True, "result": {"ok": 1}})

    box.reply = reply
    async with box.client() as client:
        responses = await asyncio.gather(*(client.post("/system/reboot/") for _ in range(5)))

    assert [response.json() for response in responses] == [{"ok": 1}] * 5
    assert box.sessions_opened == 2


async def test_a_box_that_never_accepts_the_session_is_not_asked_forever(box):
    refusal = {"success": False, "error_code": "auth_required", "msg": "Refus"}
    box.reply = lambda request: httpx.Response(200, json=refusal)
    async with box.client() as client:
        response = await client.get("/system/")

    assert response.json()["error_code"] == "auth_required"
    assert len(box.requests) == 2


async def test_a_server_started_while_the_box_is_away_recovers(box):
    box.found_at = [AWAY, endpoint()]
    async with box.client() as client:
        first = await client.get("/system/")
        second = await client.get("/system/")

    assert first.status_code == 503
    assert first.json()["error_code"] == "box_unreachable"
    assert "not a pairing problem" in first.json()["msg"]
    assert second.status_code == 200
    assert box.searches == 2


async def test_calls_made_together_share_one_search_and_its_failure(box):
    box.found_at = [AWAY, endpoint()]
    async with box.client() as client:
        away = await asyncio.gather(*(client.get("/system/") for _ in range(10)))
        back = await asyncio.gather(*(client.get("/system/") for _ in range(10)))

    assert {response.status_code for response in away} == {503}
    assert {response.status_code for response in back} == {200}
    assert box.searches == 2
    assert box.sessions_opened == 1


async def test_a_cancelled_search_does_not_take_the_other_calls_with_it(box):
    searching, found = threading.Event(), threading.Event()
    discover = box.discover

    def slow_the_first_time(settings):
        endpoint = discover(settings)
        if box.searches == 1:
            searching.set()
            found.wait(5)
        return endpoint

    box.discover = slow_the_first_time
    async with box.client() as client:
        cancelled = asyncio.create_task(client.get("/system/"))
        await asyncio.to_thread(searching.wait, 5)
        waiting = asyncio.create_task(client.get("/system/"))
        await asyncio.sleep(0)
        cancelled.cancel()
        assert (await waiting).status_code == 200
        found.set()

    assert cancelled.cancelled()


async def test_a_call_that_never_left_follows_the_box_to_its_new_address(box):
    box.found_at = [endpoint("https://old"), endpoint("https://box")]

    def reply(request: httpx.Request) -> httpx.Response:
        if request.url.host == "old":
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


async def test_a_slow_read_is_not_sent_twice_and_the_network_is_not_blamed(box):
    box.reply = _raise(httpx.ReadTimeout("timed out"))
    async with box.client() as client:
        response = await client.get("/fs/ls/abc")

    assert response.status_code == 504
    assert response.json()["error_code"] == "box_too_slow"
    assert len(box.requests) == 1


@pytest.mark.parametrize("cut", [httpx.ReadTimeout("slow"), httpx.RemoteProtocolError("closed")])
async def test_an_interrupted_write_is_never_sent_twice(box, cut):
    box.reply = _raise(cut)
    async with box.client() as client:
        response = await client.put("/wifi/config/", json={"enabled": False})

    assert response.status_code == 503
    assert "may or may not have been carried out" in response.json()["msg"]
    assert len(box.requests) == 1


async def test_another_freebox_is_read_before_anything_changes_on_it(box):
    """The laptop goes from one home to another, and both boxes are paired.

    The assistant asks for several changes at once, before it can read the first refusal.
    """
    box.store.set("uid-2", BoxCredentials(app_id="freebox-mcp", app_token="OTHER"))
    box.found_at = [endpoint(), AWAY, endpoint("https://other", "uid-2")]
    at_home = box.reply
    async with box.client() as client:
        await client.get("/fw/redir/")
        box.reply = _raise(httpx.ConnectTimeout("timed out"))
        on_the_train = await client.delete("/fw/redir/3")
        box.reply = at_home
        at_once = [await client.delete(f"/fw/redir/{number}") for number in (3, 4, 5)]
        read = await client.get("/fw/redir/")
        informed = await client.delete("/fw/redir/3")

    assert on_the_train.json()["error_code"] == "box_unreachable"
    assert [refused.json()["error_code"] for refused in at_once] == ["another_freebox"] * 3
    assert read.status_code == informed.status_code == 200
    assert [(sent.method, sent.url.host) for sent in box.requests] == [
        ("GET", "box"),
        ("DELETE", "box"),
        ("GET", "other"),
        ("DELETE", "other"),
    ]


async def test_a_change_that_comes_late_is_refused_by_the_other_freebox_too(box):
    """The first request still goes out with the old session, and only then the move shows."""
    box.store.set("uid-2", BoxCredentials(app_id="freebox-mcp", app_token="OTHER"))
    box.found_at = [endpoint(), endpoint("https://other", "uid-2")]
    at_home = box.reply
    async with box.client() as client:
        await client.get("/fw/redir/")
        box.reply = lambda request: httpx.Response(
            200, json={"success": False, "error_code": "auth_required"}
        )
        first = await client.delete("/fw/redir/3")
        box.reply = at_home
        second = await client.delete("/fw/redir/4")

    assert first.json()["error_code"] == second.json()["error_code"] == "another_freebox"
    assert [(sent.method, sent.url.host) for sent in box.requests] == [
        ("GET", "box"),
        ("DELETE", "box"),
    ]


async def test_a_pairing_made_while_the_server_runs_is_seen(tmp_path):
    unpaired = FakeBox(tmp_path, paired=False)
    async with unpaired.client() as client:
        before = await client.get("/system/")
        unpaired.store.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="APPTOKEN"))
        after = await client.get("/system/")

    assert before.status_code == 401
    assert before.json()["error_code"] == "not_registered"
    assert "freebox-mcp authorize" in before.json()["msg"]
    assert after.status_code == 200


async def test_a_pairing_removed_from_the_box_says_how_to_pair_again(box):
    box.login_refusal = "invalid_token"
    async with box.client() as client:
        removed = await client.get("/system/")
        box.login_refusal = None
        paired_again = await client.get("/system/")

    assert removed.status_code == 401
    assert removed.json()["error_code"] == "invalid_token"
    assert "freebox-mcp authorize" in removed.json()["msg"]
    assert paired_again.status_code == 200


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


@pytest.mark.parametrize("kind", ["PRIVATE KEY", "RSA PRIVATE KEY", "OpenVPN Static key V1"])
async def test_a_vpn_profile_keeps_everything_but_its_keys(box, kind):
    certificate = "-----BEGIN CERTIFICATE-----\nPUBLIC\n-----END CERTIFICATE-----"
    profile = f"remote box 1194\n{certificate}\n-----BEGIN {kind}-----\nTOP\n-----END {kind}-----\n"
    box.reply = lambda request: httpx.Response(200, text=profile)
    async with box.client() as client:
        hidden = await client.get("/vpn/download_config/openvpn/me")
    async with box.client(show_secrets=True) as client:
        shown = await client.get("/vpn/download_config/openvpn/me")

    assert hidden.text == f"remote box 1194\n{certificate}\n{PLACEHOLDER}\n"
    assert shown.text == profile


async def test_a_wireguard_profile_keeps_everything_but_its_keys(box):
    profile = "[Interface]\nPrivateKey = {0}\n[Peer]\nPublicKey = abc=\nPresharedKey = {0}\n"
    secret, hidden = profile.format("TOP="), profile.format(PLACEHOLDER)
    async with box.client() as client:
        box.reply = lambda request: httpx.Response(200, text=secret)
        as_file = await client.get("/vpn/download_config/wireguard/me")
        box.reply = lambda request: httpx.Response(
            200, json={"success": True, "result": {"file": secret}}
        )
        as_field = await client.get("/vpn_client/config/me")

    assert as_file.text == hidden
    assert as_field.json() == {"file": hidden}


@pytest.mark.parametrize("copied", [PLACEHOLDER, PLACEHOLDER.upper(), PLACEHOLDER.strip("<>")])
async def test_a_hidden_value_is_never_saved_back(box, copied):
    async with box.client() as client:
        as_json = await client.put("/wifi/bss/0", json={"config": {"key": copied}})
        as_form = await client.post("/downloads/add", data={"password": copied})

    for response in (as_json, as_form):
        assert response.status_code == 400
        assert response.json()["error_code"] == "hidden_value_sent"
    assert box.requests == []
