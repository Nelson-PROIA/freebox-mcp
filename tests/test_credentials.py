"""Where the pairing is kept: the macOS Keychain, the 0600 file, and the move between them."""

from __future__ import annotations

import subprocess

import pytest

from freebox_mcp import __main__ as cli
from freebox_mcp import keychain
from freebox_mcp.auth import BoxCredentials, FreeboxError, TokenStore
from freebox_mcp.config import Settings
from freebox_mcp.credentials import CredentialStore, open_store
from freebox_mcp.keychain import KeychainError, KeychainStore

PAIRING = BoxCredentials(app_id="freebox-mcp", app_token="TOP-SECRET", track_id=7, box_model="Mini")


class FakeSecurity:
    """The ``security`` command, keeping items in a dict and recording how it was called."""

    def __init__(self):
        self.items: dict[str, str] = {}
        self.arguments: list[list[str]] = []
        self.locked = False

    def run(self, arguments, input=None, **options):
        self.arguments.append(arguments)
        if self.locked:
            return subprocess.CompletedProcess(arguments, 36, "", "")
        if arguments[1] == "delete-generic-password":
            known = self.items.pop(arguments[arguments.index("-a") + 1], None)
            return subprocess.CompletedProcess(arguments, 0 if known else 44, "", "")
        if arguments[1] == "-i":
            words = input.split()
            self.items[words[words.index("-a") + 1]] = words[words.index("-w") + 1]
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if "-a" not in arguments:
            return subprocess.CompletedProcess(arguments, 0 if self.items else 44, "", "")
        value = self.items.get(arguments[arguments.index("-a") + 1])
        return subprocess.CompletedProcess(arguments, 0 if value else 44, f"{value or ''}\n", "")


@pytest.fixture
def security(monkeypatch) -> FakeSecurity:
    fake = FakeSecurity()
    monkeypatch.setattr(keychain.subprocess, "run", fake.run)
    monkeypatch.setattr(KeychainStore, "available", staticmethod(lambda: True))
    return fake


def test_the_token_never_appears_in_a_command_line(security):
    store = KeychainStore()
    store.set("uid-1", PAIRING)

    assert store.get("uid-1") == PAIRING
    assert store.get("uid-2") is None
    words = {word for call in security.arguments for word in call}
    assert not any(PAIRING.app_token in word or security.items["uid-1"] in word for word in words)


def test_a_pairing_with_any_box_is_known_wherever_it_is_kept(security, tmp_path):
    store = CredentialStore(TokenStore(tmp_path / "credentials.json"), KeychainStore())
    assert not store.has_any()
    store.file.set("uid-1", PAIRING)
    assert store.has_any()
    store.move_file_to_keychain()
    assert store.has_any()


@pytest.mark.parametrize("identifier", ["uid; delete-generic-password", "uid-1\n", ""])
def test_an_identifier_cannot_inject_a_command(security, identifier):
    with pytest.raises(KeychainError):
        KeychainStore().set(identifier, PAIRING)
    assert security.arguments == []


def test_a_save_the_keychain_did_not_keep_is_reported(security, monkeypatch):
    monkeypatch.setattr(security, "items", property(lambda self: {}), raising=False)
    security.locked = True
    with pytest.raises(KeychainError):
        KeychainStore().set("uid-1", PAIRING)


def test_a_locked_keychain_falls_back_to_the_file_or_says_it_is_locked(security, tmp_path):
    file = TokenStore(tmp_path / "credentials.json")
    file.set("uid-1", PAIRING)
    security.locked = True
    store = CredentialStore(file, KeychainStore())

    assert store.get("uid-1") == PAIRING
    with pytest.raises(KeychainError, match="unlock it"):
        store.get("uid-2")


def test_a_damaged_keychain_item_says_how_to_replace_it(security):
    security.items["uid-1"] = "bm90IGpzb24="
    with pytest.raises(KeychainError, match="freebox-mcp authorize"):
        KeychainStore().get("uid-1")


def test_the_move_deletes_the_file_only_after_every_copy_is_checked(security, tmp_path):
    folder = tmp_path / "freebox-mcp"
    file = TokenStore(folder / "credentials.json")
    file.set("uid-1", PAIRING)
    file.set("uid-2", BoxCredentials(app_id="freebox-mcp", app_token="OTHER"))
    store = CredentialStore(file, KeychainStore())

    assert store.move_file_to_keychain() == ["uid-1", "uid-2"]
    assert not folder.exists()
    assert store.get("uid-1") == PAIRING

    file.set("uid-1", PAIRING)
    security.locked = True
    with pytest.raises(KeychainError):
        store.move_file_to_keychain()
    assert file.get("uid-1") == PAIRING


def test_an_older_pairing_in_the_keychain_never_hides_a_newer_one(security, tmp_path):
    store = CredentialStore(TokenStore(tmp_path / "credentials.json"), KeychainStore())
    store.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="OLDER"))
    security.locked = True
    store.set("uid-1", PAIRING)
    security.locked = False

    assert store.get("uid-1") == PAIRING
    assert store.move_file_to_keychain() == ["uid-1"]
    assert KeychainStore().get("uid-1") == PAIRING


def test_new_pairings_go_to_the_keychain_on_a_mac(security, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    store = open_store(Settings())
    store.file.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="OLDER"))

    assert store.set("uid-1", PAIRING) == "the macOS Keychain"
    assert not (tmp_path / "freebox-mcp" / "credentials.json").exists()
    assert "uid-1" in security.items


@pytest.mark.parametrize("locked", [False, True])
def test_a_rehearsal_leaves_nothing_behind(security, tmp_path, monkeypatch, locked):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    security.locked = locked
    open_store(Settings()).rehearse()

    assert security.items == {}
    assert list(tmp_path.iterdir()) == []


def test_an_older_pairing_that_cannot_be_deleted_is_named(security, tmp_path):
    """The file is read first, so the pairing left in it would hide the new one for good."""
    file = TokenStore(tmp_path / "freebox-mcp" / "credentials.json")
    file.set("uid-1", BoxCredentials(app_id="freebox-mcp", app_token="OLDER"))
    store = CredentialStore(file, KeychainStore())
    file.path.parent.chmod(0o500)
    try:
        for use in (lambda: store.set("uid-1", PAIRING), store.move_file_to_keychain):
            with pytest.raises(FreeboxError, match="Delete that file yourself") as raised:
                use()
            assert str(file.path) in str(raised.value)
    finally:
        file.path.parent.chmod(0o700)


def test_a_new_pairing_survives_a_keychain_that_refuses_it(security, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    security.locked = True
    store = open_store(Settings())

    assert "credentials.json" in store.set("uid-1", PAIRING)
    assert store.get("uid-1") == PAIRING


def test_the_file_is_used_when_asked_for_or_without_a_keychain(security, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert open_store(Settings(credential_store="file")).keychain is None

    monkeypatch.setattr(KeychainStore, "available", staticmethod(lambda: False))
    assert open_store(Settings()).keychain is None
    with pytest.raises(FreeboxError, match="needs macOS"):
        open_store(Settings(credential_store="keychain"))
    with pytest.raises(FreeboxError, match="not available"):
        open_store(Settings()).move_file_to_keychain()


def test_the_command_line_never_prints_a_token(security, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    TokenStore(Settings().credentials_path).set("uid-1", PAIRING)

    assert cli.main(["migrate-credentials"]) == 0
    assert cli.main(["migrate-credentials"]) == 0
    output = capsys.readouterr()
    assert "Moved the pairing of 1 Freebox" in output.out
    assert "Nothing to move" in output.out
    assert "TOP-SECRET" not in output.out + output.err
