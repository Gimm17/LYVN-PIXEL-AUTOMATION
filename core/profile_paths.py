"""Stable, non-identifying browser profile paths and cross-process leases."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import BinaryIO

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


def _acquire_exclusive_lock(lock_file: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        lock_file.seek(0, os.SEEK_END)
        if lock_file.tell() == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        return

    import fcntl

    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _release_exclusive_lock(lock_file: BinaryIO) -> None:
    lock_file.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


class ProfileLease:
    """Exclusive OS-level ownership of one browser profile directory."""

    def __init__(self, profile_dir: Path):
        self.profile_dir = Path(profile_dir)
        self.lock_path = self.profile_dir / ".lyvn.lock"
        self._lock_file: BinaryIO | None = None

    def acquire(self) -> None:
        if self._lock_file is not None:
            return

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        lock_file = self.lock_path.open("a+b")
        try:
            _acquire_exclusive_lock(lock_file)
        except OSError as error:
            lock_file.close()
            raise AutomationError(
                "PROFILE_IN_USE",
                "Browser profile is already in use.",
            ) from error

        self._lock_file = lock_file

    def release(self) -> None:
        if self._lock_file is None:
            return

        lock_file = self._lock_file
        self._lock_file = None
        try:
            _release_exclusive_lock(lock_file)
        finally:
            lock_file.close()
