"""Auth primitives: HMAC-SHA1 session password + secure token storage."""

from __future__ import annotations

import json
import stat

import pytest

from freebox_mcp.auth import BoxCredentials, FreeboxError, TokenStore, compute_password

PAIRING = BoxCredentials(app_id="freebox-mcp", app_token="deadbeef", track_id=7)


def test_hmac_sha1_known_vector():
    # HMAC-SHA1(key="appToken123", msg="challengeABC")
    assert (
        compute_password("appToken123", "challengeABC")
        == "866f9fbd227cfeee97e4725699bf346ba3585d82"
    )
    assert len(compute_password("k", "c")) == 40  # sha1 hex, not sha256


def test_token_store_roundtrip_and_permissions(tmp_path):
    path = tmp_path / "credentials.json"
    store = TokenStore(path)
    assert store.get("uid-1") is None
    store.set("uid-1", PAIRING)
    got = store.get("uid-1")
    assert got.app_token == "deadbeef"
    assert got.app_id == "freebox-mcp"
    # file must be owner-read/write only (0600)
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600, oct(mode)
    # second box does not clobber the first
    store.set("uid-2", BoxCredentials(app_id="freebox-mcp", app_token="cafe"))
    data = json.loads(path.read_text())
    assert set(data["boxes"]) == {"uid-1", "uid-2"}


@pytest.mark.parametrize("damage", ["", "{", "[]", '{"boxes": []}'])
def test_a_damaged_file_is_never_saved_over(tmp_path, damage):
    path = tmp_path / "credentials.json"
    path.write_text(damage)
    store = TokenStore(path)

    for use in (lambda: store.get("uid-1"), lambda: store.set("uid-1", PAIRING), store.uids):
        with pytest.raises(FreeboxError, match="cannot be read") as raised:
            use()
        assert str(path) in str(raised.value)
    assert path.read_text() == damage


def test_a_file_that_cannot_be_written_is_reported(tmp_path):
    (tmp_path / "in-the-way").write_text("a file where the folder should go")
    with pytest.raises(FreeboxError, match="cannot be"):
        TokenStore(tmp_path / "in-the-way" / "credentials.json").set("uid-1", PAIRING)


def test_the_last_box_takes_the_file_with_it_wherever_it_really_is(tmp_path):
    real = tmp_path / "dotfiles" / "credentials.json"
    link = tmp_path / "config" / "credentials.json"
    real.parent.mkdir()
    link.parent.mkdir()
    link.symlink_to(real)
    store = TokenStore(link)
    store.set("uid-1", PAIRING)
    store.set("uid-2", PAIRING)
    assert link.is_symlink()
    real.with_suffix(".tmp").write_text("left by an interrupted save")

    store.remove("uid-1")
    assert store.uids() == ["uid-2"]
    store.remove("uid-2")
    assert not link.is_symlink()
    assert list(real.parent.iterdir()) == []
