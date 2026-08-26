import multiprocessing

import pytest

from core.errors import AutomationError
from core.profile_paths import ProfileLease, canonical_account_key, profile_path_for


def _child_lease_outcome(profile_dir, result_queue):
    lease = ProfileLease(profile_dir)
    try:
        lease.acquire()
    except AutomationError as error:
        result_queue.put(error.code)
    else:
        lease.release()
        result_queue.put("acquired")


def _lease_outcome_from_child(profile_dir):
    context = multiprocessing.get_context("spawn")
    result_queue = context.Queue()
    process = context.Process(
        target=_child_lease_outcome,
        args=(profile_dir, result_queue),
    )
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    return result_queue.get(timeout=1)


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


def test_profile_lease_blocks_an_active_process(tmp_path):
    first = ProfileLease(tmp_path / "profile")

    first.acquire()
    try:
        outcome = _lease_outcome_from_child(first.profile_dir)
    finally:
        first.release()

    assert outcome == "PROFILE_IN_USE"


def test_profile_lease_reacquires_after_release(tmp_path):
    lease = ProfileLease(tmp_path / "profile")

    lease.acquire()
    lease.release()

    assert _lease_outcome_from_child(lease.profile_dir) == "acquired"


def test_profile_lease_keeps_its_lock_file_after_release(tmp_path):
    profile_dir = tmp_path / "profile"
    lease = ProfileLease(profile_dir)
    lease.acquire()
    lease.release()

    assert (profile_dir / ".lyvn.lock").exists()
