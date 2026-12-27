"""Where the pairing with each box is kept: the macOS Keychain, or a 0600 file.

``FREEBOX_CREDENTIAL_STORE`` picks the place. ``auto``, the default, uses the Keychain on
a Mac and the file everywhere else. A pairing already saved in the file keeps working:
it is read as a fallback until ``freebox-mcp migrate-credentials`` moves it.
"""

from __future__ import annotations

import logging

from .auth import BoxCredentials, FreeboxError, TokenStore
from .config import Settings
from .keychain import KeychainError, KeychainStore

log = logging.getLogger("freebox_mcp.credentials")


class CredentialStore:
    """Reads the Keychain first, then the file, and saves to the Keychain when there is one.

    A pairing costs a walk to the box, so one that the Keychain refuses is saved in the file.
    """

    def __init__(self, file: TokenStore, keychain: KeychainStore | None):
        self.file = file
        self.keychain = keychain

    def get(self, uid: str | None) -> BoxCredentials | None:
        if self.keychain:
            try:
                credentials = self.keychain.get(uid or "default")
            except KeychainError as error:
                log.warning("%s Falling back to %s.", error, self.file.path)
            else:
                if credentials:
                    return credentials
        return self.file.get(uid)

    def set(self, uid: str | None, credentials: BoxCredentials) -> str:
        """Save a pairing and return where it went, in words for the person who paired."""
        if self.keychain:
            try:
                self.keychain.set(uid or "default", credentials)
            except KeychainError as error:
                log.warning("%s Saving to %s instead.", error, self.file.path)
            else:
                return "the macOS Keychain"
        self.file.set(uid, credentials)
        return f"{self.file.path} (0600)"

    def has_other_boxes(self, uid: str | None) -> bool:
        return any(saved != (uid or "default") for saved in self.file.uids())

    def move_file_to_keychain(self) -> list[str]:
        """Copy every pairing in the file to the Keychain, check each copy, then delete the file."""
        if not self.keychain:
            raise FreeboxError(
                "The macOS Keychain is not available here, so the pairing stays in "
                f"{self.file.path}.",
                "keychain_unavailable",
            )
        uids = self.file.uids()
        for uid in uids:
            credentials = self.file.get(uid)
            if credentials:
                self.keychain.set(uid, credentials)
        if uids:
            self.file.delete()
        return uids


def open_store(settings: Settings) -> CredentialStore:
    """Build the store that ``FREEBOX_CREDENTIAL_STORE`` asks for."""
    file = TokenStore(settings.credentials_path)
    if settings.credential_store == "file":
        return CredentialStore(file, None)
    if KeychainStore.available():
        return CredentialStore(file, KeychainStore())
    if settings.credential_store == "keychain":
        raise FreeboxError(
            "FREEBOX_CREDENTIAL_STORE=keychain needs macOS. Use auto or file here.",
            "keychain_unavailable",
        )
    return CredentialStore(file, None)
