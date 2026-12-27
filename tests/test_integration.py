"""End-to-end flow against a mocked Freebox (respx): discover -> session -> call.

Exercises the address, the version prefix, the HMAC session and the envelope-unwrapping
transport together, with the real clients and no real network.
"""

from __future__ import annotations

import json

import respx

from freebox_mcp.auth import BoxCredentials, compute_password
from freebox_mcp.client import build_client
from freebox_mcp.config import Settings
from freebox_mcp.credentials import open_store

DISCOVERY = {
    "box_model_name": "Freebox Server Test",
    "api_base_url": "/api/",
    "api_version": "8.0",
    "https_available": False,
    "api_domain": "test.fbxos.fr",
    "https_port": 55688,
    "uid": "box-uid",
}


@respx.mock
async def test_full_call_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    base = "https://mafreebox.freebox.fr"

    respx.get(f"{base}/api_version").respond(json=DISCOVERY)
    respx.get(f"{base}/api/v8/login/").respond(
        json={"success": True, "result": {"challenge": "chA", "logged_in": False}}
    )
    session_route = respx.post(f"{base}/api/v8/login/session/").respond(
        json={
            "success": True,
            "result": {"session_token": "S-TOKEN", "permissions": {"settings": True}},
        }
    )
    system_route = respx.get(f"{base}/api/v8/system/").respond(
        json={"success": True, "result": {"firmware_version": "4.12.1"}}
    )

    settings = Settings(credential_store="file")
    store = open_store(settings)
    store.set("box-uid", BoxCredentials(app_id="freebox-mcp", app_token="APPTOKEN"))
    client, connection = build_client(settings, store)
    try:
        resp = await client.get("/system/")
        link = await connection.link()
    finally:
        await client.aclose()

    assert resp.json() == {"firmware_version": "4.12.1"}
    assert link.session.permissions == {"settings": True}
    # the session password must be HMAC-SHA1(app_token, challenge)
    sent = session_route.calls.last.request
    assert json.loads(sent.content)["password"] == compute_password("APPTOKEN", "chA")
    # the data call carried the session token and the version-prefixed path
    sys_req = system_route.calls.last.request
    assert sys_req.headers["X-Fbx-App-Auth"] == "S-TOKEN"
    assert sys_req.url.path == "/api/v8/system/"
