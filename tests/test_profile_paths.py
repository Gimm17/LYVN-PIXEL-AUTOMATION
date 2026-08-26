import os

import pytest

from core.errors import AutomationError
from core.profile_paths import ProfileLease, canonical_account_key, profile_path_for


def test_profile_path_is_stable_and_does_not_expose_email(tmp_path):
    first = profile_path_for(" User@Example.COM ", tmp_path)
    second = profile_path_for("user@example.com", tmp_path)

    assert first == second
    assert "user" not in first.name
    assert "example" not in first.name
    assert first.name.startswith("profile_")


def test_canonical_account_key_rejects_empty_value():
    with pytest.raises(ValueError):
        canonical_account_key("  ")


def test_profile_lease_blocks_second_process_owner(tmp_path):
    first = ProfileLease(tmp_path / "profile")
    second = ProfileLease(tmp_path / "profile")

    first.acquire()
    with pytest.raises(AutomationError) as exc:
        second.acquire()

    assert exc.value.code == "PROFILE_IN_USE"
    first.release()
    second.acquire()
    second.release()


def test_profile_lease_removes_a_stale_lock(tmp_path):
    profile_dir = tmp_path / "profile"
    profile_dir.mkdir()
    lock_path = profile_dir / ".lyvn.lock"
    lock_path.write_text("2147483647\nstale-token", encoding="utf-8")

    lease = ProfileLease(profile_dir)
    lease.acquire()

    assert str(os.getpid()) in lock_path.read_text(encoding="utf-8")
    lease.release()


def test_profile_lease_does_not_remove_a_replaced_lock(tmp_path):
    profile_dir = tmp_path / "profile"
    lease = ProfileLease(profile_dir)
    lease.acquire()
    lock_path = profile_dir / ".lyvn.lock"
    lock_path.unlink()
    lock_path.write_text("99999\nnew-owner", encoding="utf-8")

    lease.release()

    assert lock_path.exists()
