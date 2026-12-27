"""The scraper never lets an old copy of a page stand in for one it could not find."""

from __future__ import annotations

import zlib

import pytest

from tools import scrape

HEADER = b"# Sphinx inventory version 2\n# Project: Freebox\n# Version: abc\n# The remainder\n"
LISTED = b"/api/v4/system/ http:get 1 system/#get -\nWifiConfig json:object 1 wifi/#WifiConfig -\n"


@pytest.fixture
def site(tmp_path, monkeypatch) -> dict[str, bytes]:
    """A documentation site by address, and a cache that holds pages of an earlier run."""
    cache = tmp_path / "html"
    cache.mkdir()
    for page in ("index", "system", "wifi"):
        (cache / f"{page}.html").write_text("old")
    monkeypatch.setattr(scrape, "DOC_BASE_URL", "https://docs/")
    monkeypatch.setattr(scrape, "HTML_DIR", cache)
    monkeypatch.setattr(scrape, "INVENTORY_PATH", tmp_path / "objects.inv")
    monkeypatch.setattr(scrape, "MANIFEST_PATH", tmp_path / "cache" / "tools" / "manifest.json")
    pages = {
        "https://docs/": b'<a href="system/">1</a> <a href="wifi/">2</a>',
        "https://docs/objects.inv": HEADER + zlib.compress(LISTED),
        "https://docs/changes/": b"new changes",
        "https://docs/system/": b"new system",
        "https://docs/wifi/": b"new wifi",
    }
    monkeypatch.setattr(scrape, "_fetch", pages.__getitem__)
    return pages


@pytest.mark.parametrize(
    "index",
    [
        b'<a href="system/">1</a> <a href="wifi/">2</a> <a href="search/">3</a>',
        b'<a href="system/">1</a>',
        b'<a href="/sdk/os/system/">1</a> <a href="/sdk/os/wifi/">2</a>',
    ],
)
def test_every_documented_page_is_fetched_again(site, index):
    site["https://docs/"] = index
    assert scrape.main() == 0
    assert (scrape.HTML_DIR / "system.html").read_bytes() == b"new system"
    assert (scrape.HTML_DIR / "wifi.html").read_bytes() == b"new wifi"
    assert '"doc_version": "abc"' in scrape.MANIFEST_PATH.read_text()


def test_a_page_without_any_command_is_fetched_too(site):
    site["https://docs/"] = b'<a href="changes/">1</a> <a href="system/">2</a>'
    assert scrape.main() == 0
    assert (scrape.HTML_DIR / "changes.html").read_bytes() == b"new changes"


def test_a_documented_page_that_is_gone_stops_the_run(site):
    del site["https://docs/wifi/"]
    with pytest.raises(KeyError):
        scrape.main()
