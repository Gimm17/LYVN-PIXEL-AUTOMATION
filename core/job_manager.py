"""Managed background jobs with per-account ownership."""
from __future__ import annotations

import re
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from threading import Event, RLock
from typing import Callable, Protocol
from uuid import uuid4

from core.errors import AutomationError
from core.profile_paths import canonical_account_key


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


_TERMINAL_STATUSES = {
    JobStatus.SUCCEEDED,
    JobStatus.FAILED,
    JobStatus.CANCELLED,
}
_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(password|passwd|token|secret|api[_-]?key)\s*([=:]\s*)"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
    re.IGNORECASE,
)
_AUTHORIZATION_RE = re.compile(
    r"(\bauthorization\s*:\s*)(?:bearer\s+)?[^\s,;]+",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    kind: str
    chat_id: int
    user_id: int
    account_key: str
    status: JobStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested: bool = False
    error_code: str | None = None
    message: str | None = None


@dataclass
class _JobState:
    record: JobRecord
    cancel_event: Event
    done_event: Event
    drivers: dict[int, _Driver]
    future: Future[None] | None
    closing: bool


class _Driver(Protocol):
    def quit(self) -> object: ...


class JobContext:
    """Worker-facing controls for one managed job."""

    def __init__(self, manager: "JobManager", job_id: str, cancel_event: Event):
        self._manager = manager
        self.job_id = job_id
        self.cancel_event = cancel_event

    def register_driver(self, driver: _Driver) -> None:
        """Register a browser driver for guaranteed manager cleanup."""
        self._manager._register_driver(self.job_id, driver)

    def unregister_driver(self, driver: _Driver) -> None:
        """Transfer cleanup responsibility away from the manager."""
        self._manager._unregister_driver(self.job_id, driver)

    def raise_if_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    def set_waiting_input(self, waiting: bool = True) -> None:
        """Move between running and waiting-for-operator states."""
        self.raise_if_cancelled()
        self._manager._set_waiting_input(self.job_id, waiting)


Worker = Callable[[JobContext], None]


class JobManager:
    """Run a bounded number of jobs and serialize work per account."""

    def __init__(self, max_workers: int):
        if max_workers < 1:
            raise ValueError("max_workers must be at least 1")
        self._lock = RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers,
            thread_name_prefix="lyvn-job",
        )
        self._jobs: dict[str, _JobState] = {}
        self._active_accounts: dict[str, str] = {}
        self._accepting = True

    def submit(
        self,
        kind: str,
        chat_id: int,
        user_id: int,
        account: str,
        worker: Worker,
    ) -> JobRecord:
        account_key = canonical_account_key(account)
        job_id = str(uuid4())
        state = _JobState(
            record=JobRecord(
                job_id=job_id,
                kind=kind,
                chat_id=chat_id,
                user_id=user_id,
                account_key=account_key,
                status=JobStatus.QUEUED,
                created_at=_utc_now(),
            ),
            cancel_event=Event(),
            done_event=Event(),
            drivers={},
            future=None,
            closing=False,
        )

        with self._lock:
            if not self._accepting:
                raise AutomationError(
                    "JOB_MANAGER_SHUTDOWN",
                    "New jobs are not accepted during shutdown.",
                )
            if account_key in self._active_accounts:
                raise AutomationError(
                    "ACCOUNT_JOB_ACTIVE",
                    "Another job is already active for this account.",
                )
            self._jobs[job_id] = state
            self._active_accounts[account_key] = job_id
            try:
                state.future = self._executor.submit(self._run_job, job_id, worker)
            except BaseException:
                self._jobs.pop(job_id, None)
                self._active_accounts.pop(account_key, None)
                raise
            return state.record

    def get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            state = self._jobs.get(job_id)
            return state.record if state is not None else None

    def wait(self, job_id: str, timeout: float | None = None) -> JobRecord:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is None:
                raise AutomationError("JOB_NOT_FOUND", "Job not found.")
            done_event = state.done_event

        if not done_event.wait(timeout):
            raise TimeoutError(f"Timed out waiting for job {job_id}")

        record = self.get(job_id)
        if record is None:  # The manager retains completed jobs.
            raise AutomationError("JOB_NOT_FOUND", "Job not found.")
        return record

    def list_for_chat(self, chat_id: int) -> list[JobRecord]:
        with self._lock:
            return [
                state.record
                for state in self._jobs.values()
                if state.record.chat_id == chat_id
            ]

    def request_cancel(self, job_id: str, chat_id: int, user_id: int) -> bool:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is None:
                return False
            record = state.record
            if record.chat_id != chat_id or record.user_id != user_id:
                return False
            if record.status in _TERMINAL_STATUSES:
                return False
            state.record = replace(record, cancel_requested=True)
            state.cancel_event.set()
            if (
                record.status == JobStatus.QUEUED
                and state.future is not None
                and state.future.cancel()
            ):
                self._finish(
                    job_id,
                    JobStatus.CANCELLED,
                    "JOB_CANCELLED",
                    "Job cancelled.",
                )
        self._close_drivers(job_id)
        return True

    def _run_job(self, job_id: str, worker: Worker) -> None:
        with self._lock:
            state = self._jobs[job_id]
            if state.cancel_event.is_set():
                status = JobStatus.CANCELLED
                error_code = "JOB_CANCELLED"
                message = "Job cancelled."
                context = None
            else:
                status = JobStatus.SUCCEEDED
                error_code = None
                message = None
                context = JobContext(self, job_id, state.cancel_event)
            state.record = replace(
                state.record,
                status=(JobStatus.RUNNING if context is not None else status),
                started_at=(_utc_now() if context is not None else None),
            )

        try:
            if context is not None:
                worker(context)
                if context.cancel_event.is_set():
                    status = JobStatus.CANCELLED
                    error_code = "JOB_CANCELLED"
                    message = "Job cancelled."
        except AutomationError as error:
            if error.code == "JOB_CANCELLED" or state.cancel_event.is_set():
                status = JobStatus.CANCELLED
                error_code = "JOB_CANCELLED"
                message = "Job cancelled."
            else:
                status = JobStatus.FAILED
                error_code = error.code
                message = _sanitize_public_message(error.public_message)
        except BaseException:
            if state.cancel_event.is_set():
                status = JobStatus.CANCELLED
                error_code = "JOB_CANCELLED"
                message = "Job cancelled."
            else:
                status = JobStatus.FAILED
                error_code = "UNEXPECTED_ERROR"
                message = "Job failed unexpectedly."
        finally:
            self._close_drivers(job_id)
            self._finish(job_id, status, error_code, message)

    def _finish(
        self,
        job_id: str,
        status: JobStatus,
        error_code: str | None,
        message: str | None,
    ) -> None:
        with self._lock:
            state = self._jobs[job_id]
            if state.record.status in _TERMINAL_STATUSES:
                return
            state.record = replace(
                state.record,
                status=status,
                finished_at=_utc_now(),
                error_code=error_code,
                message=message,
            )
            if self._active_accounts.get(state.record.account_key) == job_id:
                self._active_accounts.pop(state.record.account_key, None)
            state.done_event.set()

    def _set_waiting_input(self, job_id: str, waiting: bool) -> None:
        with self._lock:
            state = self._jobs[job_id]
            expected = JobStatus.RUNNING if waiting else JobStatus.WAITING_INPUT
            if state.record.status != expected:
                raise RuntimeError(
                    f"Cannot change waiting state from {state.record.status.value}"
                )
            state.record = replace(
                state.record,
                status=JobStatus.WAITING_INPUT if waiting else JobStatus.RUNNING,
            )

    def _register_driver(self, job_id: str, driver: _Driver) -> None:
        close_immediately = False
        with self._lock:
            state = self._jobs[job_id]
            if (
                state.closing
                or state.cancel_event.is_set()
                or state.record.status in _TERMINAL_STATUSES
                or not self._accepting
            ):
                close_immediately = True
            else:
                state.drivers[id(driver)] = driver
        if close_immediately:
            _safe_quit(driver)

    def _unregister_driver(self, job_id: str, driver: _Driver) -> None:
        with self._lock:
            state = self._jobs[job_id]
            state.drivers.pop(id(driver), None)

    def _close_drivers(self, job_id: str) -> None:
        with self._lock:
            state = self._jobs[job_id]
            state.closing = True
            drivers = list(state.drivers.values())
            state.drivers.clear()
        for driver in drivers:
            _safe_quit(driver)

    def shutdown(self, timeout: float | None = 10.0) -> None:
        """Cancel active jobs and wait at most ``timeout`` seconds for workers."""
        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative or None")

        with self._lock:
            self._accepting = False
            active_job_ids: list[str] = []
            active_futures: list[Future[None]] = []
            for job_id, state in self._jobs.items():
                if state.record.status not in _TERMINAL_STATUSES:
                    state.record = replace(state.record, cancel_requested=True)
                    state.cancel_event.set()
                    if (
                        state.record.status == JobStatus.QUEUED
                        and state.future is not None
                        and state.future.cancel()
                    ):
                        self._finish(
                            job_id,
                            JobStatus.CANCELLED,
                            "JOB_CANCELLED",
                            "Job cancelled.",
                        )
                    else:
                        active_job_ids.append(job_id)
                        if state.future is not None:
                            active_futures.append(state.future)
        for job_id in active_job_ids:
            self._close_drivers(job_id)

        _, pending = wait_futures(active_futures, timeout=timeout)
        self._executor.shutdown(wait=not pending, cancel_futures=True)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sanitize_public_message(message: str) -> str:
    """Bound public errors and redact common credential-bearing values."""
    cleaned = " ".join(str(message).split())
    cleaned = _SECRET_ASSIGNMENT_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _AUTHORIZATION_RE.sub(r"\1[REDACTED]", cleaned)[:500]
    return cleaned or "Job failed."


def _safe_quit(driver: _Driver) -> None:
    try:
        driver.quit()
    except BaseException:
        # Cleanup is best-effort and must not hide the worker's outcome.
        pass
