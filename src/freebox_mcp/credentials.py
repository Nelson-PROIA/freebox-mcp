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

UNNAMED_BOX = "default"
REHEARSAL = "write-test"


class CredentialStore:
    """Reads the Keychain first, then the file, and saves to the Keychain when there is one.

    A pairing costs a walk to the box, so one that the Keychain refuses is saved in the file.
    """

    def __init__(self, file: TokenStore, keychain: KeychainStore | None):
        self.file = file
        self.keychain = keychain

    def get(self, uid: str | None) -> BoxCredentials | None:
        box = uid or UNNAMED_BOX
        refusal = None
        if self.keychain:
            try:
                if credentials := self.keychain.get(box):
                    return credentials
            except KeychainError as error:
                refusal = error
        credentials = self.file.get(box)
        if refusal and credentials is None:
            raise refusal
        if refusal:
            log.warning("%s Using the pairing in %s.", refusal, self.file.path)
        return credentials

    def set(self, uid: str | None, credentials: BoxCredentials) -> str:
        """Save a pairing and return where it went, in words for the person who paired."""
        box = uid or UNNAMED_BOX
        if self.keychain:
            try:
                self.keychain.set(box, credentials)
            except KeychainError as error:
                log.warning("%s Saving to %s instead.", error, self.file.path)
            else:
                self.file.remove(box)
                return "the macOS Keychain"
        self.file.set(box, credentials)
        return f"{self.file.path} (0600)"

    def rehearse(self) -> None:
        """Save a test entry and remove it, so that no pairing is lost after the walk to the box."""
        self.set(REHEARSAL, BoxCredentials(REHEARSAL, REHEARSAL))
        self.file.remove(REHEARSAL)
        if self.keychain:
            try:
                self.keychain.remove(REHEARSAL)
            except KeychainError as error:
                log.warning("%s", error)

    def has_other_boxes(self, uid: str | None) -> bool:
        return any(saved != (uid or UNNAMED_BOX) for saved in self.file.uids())

    def move_file_to_keychain(self) -> tuple[list[str], list[str]]:
        """Copy the pairings in the file to the Keychain, check each copy, then delete the file.

        Returns the boxes that were moved, and those whose pairing the Keychain already had: that
        one was made later, so it stays.
        """
        if not self.keychain:
            raise FreeboxError(
                "The macOS Keychain is not available here, so the pairing stays in "
                f"{self.file.path}.",
                "keychain_unavailable",
            )
        moved, already_there = [], []
        for uid in self.file.uids():
            credentials = self.file.get(uid)
            if self.keychain.get(uid):
                already_there.append(uid)
            elif credentials:
                self.keychain.set(uid, credentials)
                moved.append(uid)
        if moved or already_there:
            self.file.delete()
        return moved, already_there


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
