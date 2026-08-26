"""Stable, non-identifying browser profile paths and leases."""
from __future__ import annotations

import ctypes
import hashlib
import os
import secrets
from pathlib import Path

import config
from core.errors import AutomationError


def canonical_account_key(email: str) -> str:
    """Normalize an account identifier used for profile derivation."""
    key = email.strip().lower()
    if not key:
        raise ValueError("email must not be empty")
    return key


def profile_path_for(email: str, root: Path = config.PROFILES_DIR) -> Path:
    """Return the deterministic opaque profile directory for an account."""
    key = canonical_account_key(email)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    return Path(root) / f"profile_{digest}"


def _pid_is_running(pid: int) -> bool:
    """Check liveness without sending a signal or otherwise touching a process."""
    if pid <= 0:
        return False

    if os.name == "nt":
        process_query_limited_information = 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if handle:
            kernel32.CloseHandle(handle)
            return True
        # Access denied is ambiguous, so retain the lock rather than risk sharing.
        return ctypes.get_last_error() == 5

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ProfileLease:
    """Exclusive cross-process ownership marker for one profile directory."""

    def __init__(self, profile_dir: Path):
        self.profile_dir = Path(profile_dir)
        self.lock_path = self.profile_dir / ".lyvn.lock"
        self._contents: str | None = None

    def acquire(self) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        contents = f"{os.getpid()}\n{secrets.token_hex(16)}"

        while True:
            try:
                fd = os.open(
                    self.lock_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
            except FileExistsError:
                if not self._remove_stale_lock():
                    raise AutomationError(
                        "PROFILE_IN_USE",
                        "Browser profile is already in use.",
                    )
                continue

            try:
                os.write(fd, contents.encode("utf-8"))
            finally:
                os.close(fd)
            self._contents = contents
            return

    def release(self) -> None:
        if self._contents is None:
            return
        try:
            if self.lock_path.read_text(encoding="utf-8") == self._contents:
                self.lock_path.unlink()
        except FileNotFoundError:
            pass
        finally:
            self._contents = None

    def _remove_stale_lock(self) -> bool:
        try:
            lock_contents = self.lock_path.read_text(encoding="utf-8")
            pid = int(lock_contents.splitlines()[0])
        except (FileNotFoundError, ValueError, IndexError):
            pid = 0

        if _pid_is_running(pid):
            return False

        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass
        return True
