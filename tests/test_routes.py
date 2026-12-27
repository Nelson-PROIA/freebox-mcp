"""An identifier never turns one command into another, whatever tool or person sends it."""

from __future__ import annotations

from urllib.parse import quote

import pytest

from freebox_mcp.routes import Routes


@pytest.fixture(scope="module")
def routes(spec) -> Routes:
    return Routes(spec["paths"])


@pytest.mark.parametrize(
    ("path", "identifier"),
    [
        ("/fs/info/", "L0ZyZWVib3gvTm/DqWwvYQ=="),
        ("/fs/ls/", "L0ZyZWVib3gvTm/DqWwvYQ=="),
        ("/dl/", "L0ZyZWVib3gvTm/DqWwvYQ=="),
        ("/downloads/35/trackers/", "udp://tracker.example.com:80/announce"),
        ("/lan/browser/pub/", "ether-00:11:22:33:44:55"),
        ("/downloads/", "35"),
        ("/vpn/user/", "first.last"),
    ],
)
def test_identifiers_as_the_box_lists_them_are_accepted(routes, path, identifier):
    assert routes.accept(path + quote(identifier, safe=""))


@pytest.mark.parametrize(
    ("path", "identifier"),
    [
        ("/downloads/", "35/erase"),
        ("/downloads/", "35\\erase"),
        ("/downloads/", "35%2Ferase"),
        ("/downloads/", "feeds/3"),
        ("/lan/browser/", "pub/ether-00:11:22:33:44:55"),
        ("/fs/info/", "../../wifi/bss"),
        ("/fs/info/", "..%2F..%2Fwifi%2Fbss"),
        ("/fs/info/", ".."),
        ("/downloads/35/trackers/", "udp://tracker/../../../../system/reboot"),
    ],
)
def test_an_identifier_that_would_reach_another_command_is_refused(routes, path, identifier):
    assert not routes.accept(path + quote(identifier, safe=""))
