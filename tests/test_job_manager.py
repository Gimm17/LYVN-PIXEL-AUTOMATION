from dataclasses import FrozenInstanceError
from threading import Event
from time import monotonic
from unittest.mock import MagicMock

import pytest

from core.errors import AutomationError
from core.job_manager import JobManager, JobStatus


def test_job_moves_queued_running_succeeded():
    gate = Event()
    manager = JobManager(max_workers=1)
    try:
        job = manager.submit(
            "claim", 10, 20, "a@example.com", lambda ctx: gate.wait(1)
        )

        assert job.status in {JobStatus.QUEUED, JobStatus.RUNNING}
        gate.set()
        assert manager.wait(job.job_id, timeout=2).status == JobStatus.SUCCEEDED
    finally:
        gate.set()
        manager.shutdown()


def test_duplicate_active_account_is_rejected():
    gate = Event()
    manager = JobManager(max_workers=1)
    try:
        manager.submit(
            "claim", 10, 20, "a@example.com", lambda ctx: gate.wait(1)
        )

        with pytest.raises(AutomationError) as exc_info:
            manager.submit("claim", 10, 20, "A@example.com", lambda ctx: None)

        assert exc_info.value.code == "ACCOUNT_JOB_ACTIVE"
    finally:
        gate.set()
        manager.shutdown()


def test_cancel_sets_event_and_closes_registered_driver():
    started = Event()
    driver = MagicMock()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)
        started.set()
        ctx.cancel_event.wait(2)
        ctx.raise_if_cancelled()

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)
        assert started.wait(1)

        assert manager.request_cancel(job.job_id, chat_id=10, user_id=20) is True
        assert manager.wait(job.job_id, 2).status == JobStatus.CANCELLED
        driver.quit.assert_called_once()
    finally:
        manager.shutdown()


def test_cancel_closes_driver_before_noncooperative_worker_returns():
    started = Event()
    release = Event()
    driver = MagicMock()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)
        started.set()
        release.wait(2)

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)
        assert started.wait(1)

        assert manager.request_cancel(job.job_id, chat_id=10, user_id=20) is True

        driver.quit.assert_called_once_with()
        assert manager.get(job.job_id).cancel_requested is True
    finally:
        release.set()
        manager.shutdown()


def test_worker_exception_becomes_sanitized_failed_job():
    manager = JobManager(max_workers=1)
    try:
        job = manager.submit(
            "claim",
            10,
            20,
            "a@example.com",
            lambda ctx: (_ for _ in ()).throw(RuntimeError("password=secret")),
        )

        result = manager.wait(job.job_id, 2)

        assert result.status == JobStatus.FAILED
        assert result.error_code == "UNEXPECTED_ERROR"
        assert "secret" not in (result.message or "")
    finally:
        manager.shutdown()


def test_worker_base_exception_is_recorded_as_failed():
    class FatalWorkerError(BaseException):
        pass

    manager = JobManager(max_workers=1)
    try:
        job = manager.submit(
            "claim",
            10,
            20,
            "a@example.com",
            lambda ctx: (_ for _ in ()).throw(FatalWorkerError("token=secret")),
        )

        result = manager.wait(job.job_id, 2)

        assert result.status == JobStatus.FAILED
        assert result.error_code == "UNEXPECTED_ERROR"
        assert "secret" not in (result.message or "")
    finally:
        manager.shutdown()


def test_automation_error_message_redacts_credential_values():
    manager = JobManager(max_workers=1)

    def worker(ctx):
        raise AutomationError(
            "LOGIN_FAILED",
            "Login failed: password=secret token=abc123",
        )

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)

        result = manager.wait(job.job_id, 2)

        assert result.error_code == "LOGIN_FAILED"
        assert "secret" not in (result.message or "")
        assert "abc123" not in (result.message or "")
        assert "[REDACTED]" in (result.message or "")
    finally:
        manager.shutdown()


def test_waiting_input_can_transition_back_to_running():
    waiting = Event()
    resume = Event()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.set_waiting_input()
        waiting.set()
        resume.wait(1)
        ctx.set_waiting_input(False)

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)
        assert waiting.wait(1)
        assert manager.get(job.job_id).status == JobStatus.WAITING_INPUT

        resume.set()
        assert manager.wait(job.job_id, 2).status == JobStatus.SUCCEEDED
    finally:
        resume.set()
        manager.shutdown()


def test_get_and_list_return_immutable_chat_scoped_records():
    gate = Event()
    manager = JobManager(max_workers=1)
    try:
        first = manager.submit(
            "claim", 10, 20, "a@example.com", lambda ctx: gate.wait(1)
        )
        manager.submit("claim", 11, 20, "b@example.com", lambda ctx: None)

        listed = manager.list_for_chat(10)

        assert [record.job_id for record in listed] == [first.job_id]
        assert manager.get(first.job_id) == listed[0]
        with pytest.raises(FrozenInstanceError):
            listed[0].message = "mutated"
    finally:
        gate.set()
        manager.shutdown()


def test_cancel_rejects_non_owner_without_signalling_worker():
    started = Event()
    release = Event()
    cancellation_seen = Event()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        started.set()
        release.wait(1)
        if ctx.cancel_event.is_set():
            cancellation_seen.set()

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)
        assert started.wait(1)

        assert manager.request_cancel(job.job_id, chat_id=10, user_id=99) is False
        assert manager.request_cancel(job.job_id, chat_id=99, user_id=20) is False
        release.set()
        assert manager.wait(job.job_id, 2).status == JobStatus.SUCCEEDED
        assert not cancellation_seen.is_set()
    finally:
        release.set()
        manager.shutdown()


def test_queued_cancellation_finishes_without_waiting_for_worker_slot():
    first_started = Event()
    release_first = Event()
    queued_worker = MagicMock()
    manager = JobManager(max_workers=1)
    try:
        manager.submit(
            "claim",
            10,
            20,
            "a@example.com",
            lambda ctx: (first_started.set(), release_first.wait(1)),
        )
        assert first_started.wait(1)
        queued = manager.submit(
            "claim", 10, 20, "b@example.com", queued_worker
        )

        assert manager.request_cancel(queued.job_id, chat_id=10, user_id=20)
        assert manager.wait(queued.job_id, 0.2).status == JobStatus.CANCELLED
        queued_worker.assert_not_called()
    finally:
        release_first.set()
        manager.shutdown()


def test_unregister_driver_transfers_cleanup_responsibility():
    driver = MagicMock()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)
        ctx.unregister_driver(driver)

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)

        assert manager.wait(job.job_id, 2).status == JobStatus.SUCCEEDED
        driver.quit.assert_not_called()
    finally:
        manager.shutdown()


def test_terminal_job_releases_account_for_resubmission():
    manager = JobManager(max_workers=1)
    try:
        first = manager.submit("claim", 10, 20, "a@example.com", lambda ctx: None)
        assert manager.wait(first.job_id, 2).status == JobStatus.SUCCEEDED

        second = manager.submit("claim", 10, 20, "A@example.com", lambda ctx: None)

        assert manager.wait(second.job_id, 2).status == JobStatus.SUCCEEDED
    finally:
        manager.shutdown()


def test_shutdown_cancels_jobs_closes_drivers_and_rejects_submissions():
    started = Event()
    driver = MagicMock()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)
        started.set()
        ctx.cancel_event.wait(1)
        ctx.raise_if_cancelled()

    job = manager.submit("claim", 10, 20, "a@example.com", worker)
    assert started.wait(1)

    manager.shutdown()

    assert manager.get(job.job_id).status == JobStatus.CANCELLED
    assert manager.get(job.job_id).cancel_requested is True
    driver.quit.assert_called_once()
    with pytest.raises(AutomationError) as exc_info:
        manager.submit("claim", 10, 20, "b@example.com", lambda ctx: None)
    assert exc_info.value.code == "JOB_MANAGER_SHUTDOWN"


def test_shutdown_wait_is_bounded_for_noncooperative_worker():
    started = Event()
    release = Event()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        started.set()
        release.wait(2)

    job = manager.submit("claim", 10, 20, "a@example.com", worker)
    assert started.wait(1)

    before = monotonic()
    try:
        manager.shutdown(timeout=0.02)
        elapsed = monotonic() - before

        assert elapsed < 0.5
        assert manager.get(job.job_id).cancel_requested is True
    finally:
        release.set()
        manager.shutdown()

    assert manager.wait(job.job_id, 1).status == JobStatus.CANCELLED


def test_fatal_driver_quit_failure_cannot_block_terminal_publication():
    class FatalQuitError(BaseException):
        pass

    class FatalQuitDriver:
        def __init__(self):
            self.quit_calls = 0

        def quit(self):
            self.quit_calls += 1
            raise FatalQuitError("cleanup failed")

    driver = FatalQuitDriver()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)

        assert manager.wait(job.job_id, 1).status == JobStatus.SUCCEEDED
        assert driver.quit_calls == 1
        replacement = manager.submit(
            "claim", 10, 20, "A@example.com", lambda ctx: None
        )
        assert manager.wait(replacement.job_id, 1).status == JobStatus.SUCCEEDED
    finally:
        manager.shutdown(timeout=1)


def test_driver_registered_during_finalization_is_closed_immediately():
    quit_started = Event()
    allow_quit = Event()
    worker_ready = Event()
    finish_worker = Event()
    contexts = []

    class BlockingDriver:
        def quit(self):
            quit_started.set()
            allow_quit.wait(1)

    class RecordingDriver:
        def __init__(self):
            self.quit_calls = 0

        def quit(self):
            self.quit_calls += 1

    first_driver = BlockingDriver()
    late_driver = RecordingDriver()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        contexts.append(ctx)
        ctx.register_driver(first_driver)
        worker_ready.set()
        finish_worker.wait(1)

    try:
        job = manager.submit("claim", 10, 20, "a@example.com", worker)
        assert worker_ready.wait(1)
        finish_worker.set()
        assert quit_started.wait(1)

        contexts[0].register_driver(late_driver)
        allow_quit.set()

        assert manager.wait(job.job_id, 1).status == JobStatus.SUCCEEDED
        assert late_driver.quit_calls == 1
        assert manager._jobs[job.job_id].drivers == {}
    finally:
        finish_worker.set()
        allow_quit.set()
        manager.shutdown(timeout=1)
