"""App tokens in the macOS Keychain, through the ``security`` command every Mac ships.

The app token opens an API session with every right granted on the box, so on a Mac it
belongs in the Keychain rather than in a file. ``security`` is used instead of a Python
keyring library to keep the runtime at two dependencies. The token is handed over on
standard input, never as an argument, where any local process listing would show it.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict

from .auth import BoxCredentials, FreeboxError

SECURITY = "/usr/bin/security"
SERVICE = "freebox-mcp"
ITEM_NOT_FOUND = 44

_ACCOUNT = re.compile(r"[A-Za-z0-9._-]+")


class KeychainError(FreeboxError):
    """The Keychain could not be used: locked, access refused, or no answer in time."""


class KeychainStore:
    """One Keychain item per paired box, under the service name ``freebox-mcp``."""

    def __init__(self, timeout: float = 30.0):
        self._timeout = timeout

    @staticmethod
    def available() -> bool:
        return sys.platform == "darwin" and os.access(SECURITY, os.X_OK)

    def get(self, uid: str) -> BoxCredentials | None:
        reply = self._run([SECURITY, "find-generic-password", "-s", SERVICE, "-a", uid, "-w"], uid)
        if reply.returncode == ITEM_NOT_FOUND:
            return None
        if reply.returncode != 0:
            raise KeychainError(
                "The macOS Keychain did not give the Freebox pairing (code "
                f"{reply.returncode}). It may be locked: unlock it, then try again.",
                "keychain_unavailable",
            )
        try:
            return BoxCredentials(**json.loads(base64.b64decode(reply.stdout.strip())))
        except (ValueError, TypeError) as error:
            raise KeychainError(
                "The Freebox pairing in the macOS Keychain is damaged. Run `freebox-mcp "
                "authorize` to replace it.",
                "keychain_unavailable",
            ) from error

    def set(self, uid: str, credentials: BoxCredentials) -> None:
        """Save the pairing, then read it back, because ``security -i`` reports no failure."""
        secret = base64.b64encode(json.dumps(asdict(credentials)).encode()).decode()
        command = f"add-generic-password -U -s {SERVICE} -a {uid} -w {secret}\n"
        self._run([SECURITY, "-i"], uid, stdin=command)
        if self.get(uid) != credentials:
            raise KeychainError(
                "The macOS Keychain did not keep the Freebox pairing.", "keychain_unavailable"
            )

    def holds_any(self) -> bool:
        """Whether any box is paired. This asks for no secret, so macOS shows no access prompt."""
        return self._run([SECURITY, "find-generic-password", "-s", SERVICE]).returncode == 0

    def remove(self, uid: str) -> None:
        self._run([SECURITY, "delete-generic-password", "-s", SERVICE, "-a", uid], uid)

    def _run(
        self, arguments: list[str], uid: str | None = None, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if uid is not None and not _ACCOUNT.fullmatch(uid):
            raise KeychainError(f"Unexpected Freebox identifier {uid!r}.", "keychain_unavailable")
        try:
            return subprocess.run(
                arguments,
                input=stdin,
                stdin=None if stdin is not None else subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise KeychainError(
                "The macOS Keychain did not answer. It may be locked: unlock it, then try again.",
                "keychain_unavailable",
            ) from error
