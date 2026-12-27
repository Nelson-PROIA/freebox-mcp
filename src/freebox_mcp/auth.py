"""Freebox authentication: app registration + session challenge (HMAC-SHA1).

Flow (https://dev.freebox.fr/sdk/os/login/):
  1. POST /login/authorize/  {app_id, app_name, app_version, device_name}
        -> {app_token, track_id}   (user must approve on the Freebox LCD)
  2. poll GET /login/authorize/{track_id} until status == "granted"
  3. GET  /login/                -> {challenge}
  4. password = HMAC-SHA1(app_token, challenge)
  5. POST /login/session/  {app_id, password} -> {session_token, permissions}

The long-lived ``app_token`` is the only real secret. The box sends it once, in step 1.
Afterwards only the HMAC of each challenge goes over the network, and the token is never logged.
``credentials`` decides where it is kept: the macOS Keychain, or the 0600 file that
``TokenStore`` writes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx


class FreeboxError(RuntimeError):
    def __init__(self, message: str, error_code: str | None = None):
        super().__init__(message)
        self.error_code = error_code


def compute_password(app_token: str, challenge: str) -> str:
    """Session password = HMAC-SHA1(app_token, challenge), hex digest."""
    return hmac.new(app_token.encode(), challenge.encode(), hashlib.sha1).hexdigest()


def _result(resp: httpx.Response) -> dict:
    body = resp.json()
    if not body.get("success", False):
        raise FreeboxError(body.get("msg", "Freebox API error"), body.get("error_code"))
    return body.get("result", {})


# --------------------------------------------------------------------------- #
# Credential storage
# --------------------------------------------------------------------------- #
@dataclass
class BoxCredentials:
    app_id: str
    app_token: str
    track_id: int | None = None
    box_model: str | None = None


class TokenStore:
    """Pairings in a file that only its owner can read (mode 0600).

    A file that is there but cannot be read is an error, never an empty store: saving over it
    would destroy the pairings it holds.
    """

    def __init__(self, path: Path):
        self.path = path

    def get(self, uid: str) -> BoxCredentials | None:
        entry = self._load()["boxes"].get(uid)
        return BoxCredentials(**entry) if entry else None

    def uids(self) -> list[str]:
        return sorted(self._load()["boxes"])

    def set(self, uid: str, credentials: BoxCredentials) -> None:
        saved = self._load()
        saved["boxes"][uid] = asdict(credentials)
        self._save(saved)

    def remove(self, uid: str) -> None:
        """Forget one box, and delete the file along with the last one."""
        saved = self._load()
        if saved["boxes"].pop(uid, None) is None:
            return
        if saved["boxes"]:
            self._save(saved)
        else:
            self.delete()

    def delete(self) -> None:
        """Remove the file, what an interrupted save left beside it, and its folder once empty."""
        target = self.path.resolve()
        try:
            for leftover in (target.with_suffix(".tmp"), target, self.path):
                leftover.unlink(missing_ok=True)
        except OSError as error:
            raise FreeboxError(
                f"The older pairing in {self.path} cannot be deleted ({error.strerror}). Delete "
                "that file yourself: it is used before the pairing in the Keychain.",
                "credentials_not_deleted",
            ) from error
        try:
            self.path.parent.rmdir()
        except OSError:
            pass

    def _load(self) -> dict:
        try:
            saved = json.loads(self.path.read_text())
            if not isinstance(saved, dict) or not isinstance(saved.setdefault("boxes", {}), dict):
                raise TypeError("unexpected content")
        except FileNotFoundError:
            return {"version": 1, "boxes": {}}
        except (OSError, ValueError, TypeError) as error:
            raise FreeboxError(
                f"The pairing saved in {self.path} cannot be read ({error}). Repair or delete that "
                "file, then run `freebox-mcp authorize`.",
                "credentials_unreadable",
            ) from error
        return saved

    def _save(self, saved: dict) -> None:
        """Replace the file in one step, through a new one that nobody else could ever read."""
        target = self.path.resolve()
        draft = target.with_suffix(".tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            draft.unlink(missing_ok=True)
            with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as new:
                json.dump(saved, new, indent=2)
            os.replace(draft, target)
        except OSError as error:
            raise FreeboxError(
                f"The pairing cannot be saved in {self.path} ({error.strerror}).",
                "credentials_not_saved",
            ) from error


# --------------------------------------------------------------------------- #
# Registration (interactive — used by the CLI)
# --------------------------------------------------------------------------- #
@dataclass
class AuthorizationRequest:
    app_token: str
    track_id: int


def request_authorization(
    http: httpx.Client, prefix: str, app_id: str, app_name: str, app_version: str, device_name: str
) -> AuthorizationRequest:
    res = _result(
        http.post(
            f"{prefix}/login/authorize/",
            json={
                "app_id": app_id,
                "app_name": app_name,
                "app_version": app_version,
                "device_name": device_name,
            },
        )
    )
    return AuthorizationRequest(app_token=res["app_token"], track_id=res["track_id"])


def poll_authorization(http: httpx.Client, prefix: str, track_id: int) -> str:
    """Return the current authorization status: unknown/pending/granted/denied/timeout."""
    res = _result(http.get(f"{prefix}/login/authorize/{track_id}"))
    return res.get("status", "unknown")


def wait_for_authorization(
    http: httpx.Client, prefix: str, track_id: int, timeout: float = 90.0, interval: float = 2.0
) -> str:
    deadline = time.monotonic() + timeout
    status = "pending"
    while time.monotonic() < deadline:
        status = poll_authorization(http, prefix, track_id)
        if status != "pending":
            return status
        time.sleep(interval)
    return status


# --------------------------------------------------------------------------- #
# Session (used at runtime, async)
# --------------------------------------------------------------------------- #
@dataclass
class Session:
    session_token: str
    permissions: dict


async def open_session(
    http: httpx.AsyncClient, api_root: str, app_id: str, app_token: str
) -> Session:
    """Open a session on ``api_root``, e.g. ``https://box.fbxos.fr:55688/api/v16``."""
    login = await http.get(f"{api_root}/login/")
    challenge = _result(login)["challenge"]
    password = compute_password(app_token, challenge)
    resp = await http.post(
        f"{api_root}/login/session/", json={"app_id": app_id, "password": password}
    )
    res = _result(resp)
    return Session(session_token=res["session_token"], permissions=res.get("permissions", {}))
