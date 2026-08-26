"""Job-scoped challenge requests with owner isolation and input validation."""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Callable, Protocol

from core.errors import AutomationError


_OTP_RE = re.compile(r"^[0-9]{4,10}$")
_PHONE_RE = re.compile(r"^[0-9+() -]{6,24}$")


class _JobContext(Protocol):
    def set_waiting_input(self, waiting: bool = True) -> None: ...


@dataclass(frozen=True)
class ChallengeNotice:
    job_id: str
    chat_id: int
    user_id: int
    prompt: str
    kind: str
    screenshot_path: Path | None
    callback_data: str


@dataclass
class BridgeRequest:
    job_id: str
    chat_id: int
    user_id: int
    prompt: str
    kind: str
    timeout_seconds: int | float
    screenshot_path: Path | None = None
    answer: str = ""
    cancelled: bool = False
    timed_out: bool = False
    created_at: float = field(default_factory=monotonic)
    _event: threading.Event = field(default_factory=threading.Event, repr=False)
    _registry: BridgeRegistry | None = field(default=None, repr=False)
    _published: bool = field(default=False, repr=False)

    @property
    def is_pending(self) -> bool:
        return self._published and not self._event.is_set()

    def wait(self) -> BridgeRequest:
        if not self._event.wait(timeout=self.timeout_seconds):
            registry = self._registry
            if registry is not None:
                registry._timeout(self)
            else:
                self.timed_out = True
                self._event.set()
        return self


@dataclass(frozen=True)
class _Registration:
    chat_id: int
    user_id: int
    job_context: _JobContext | None


class BridgeRegistry:
    """Own challenge requests by job, Telegram chat, and Telegram user."""

    def __init__(
        self,
        timeout_seconds: int | float = 300,
        notifier: Callable[[ChallengeNotice], object] | None = None,
        job_manager=None,
    ):
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must be non-negative")
        self.timeout_seconds = timeout_seconds
        self.notifier = notifier
        self.job_manager = job_manager
        self._lock = threading.RLock()
        self._registrations: dict[str, _Registration] = {}
        self._pending: dict[str, BridgeRequest] = {}

    def register(
        self,
        job_id: str,
        chat_id: int,
        user_id: int,
        *,
        job_context: _JobContext | None = None,
    ) -> None:
        registration = _Registration(chat_id, user_id, job_context)
        with self._lock:
            current = self._registrations.get(job_id)
            if current is not None and current != registration:
                raise AutomationError(
                    "BRIDGE_JOB_ALREADY_REGISTERED",
                    "Challenge bridge is already registered for this job.",
                )
            self._registrations[job_id] = registration

    def begin(
        self,
        job_id: str,
        kind: str,
        prompt: str,
        *,
        screenshot_path: str | Path | None = None,
        _on_published: Callable[[BridgeRequest], object] | None = None,
    ) -> BridgeRequest:
        normalized_kind = kind.strip().lower()
        path = Path(screenshot_path) if screenshot_path is not None else None
        if path is not None and not path.is_file():
            path = None

        with self._lock:
            registration = self._registrations.get(job_id)
            if registration is None:
                raise AutomationError(
                    "BRIDGE_JOB_NOT_REGISTERED",
                    "Challenge bridge is not registered for this job.",
                )
            if job_id in self._pending:
                raise AutomationError(
                    "CHALLENGE_ALREADY_PENDING",
                    "This job already has a pending challenge.",
                )
            request = BridgeRequest(
                job_id=job_id,
                chat_id=registration.chat_id,
                user_id=registration.user_id,
                prompt=prompt,
                kind=normalized_kind,
                timeout_seconds=self.timeout_seconds,
                screenshot_path=path,
                _registry=self,
            )
            # Reserving the job slot with the request makes concurrent begin()
            # calls fail before either can overwrite the other.
            self._pending[job_id] = request

        try:
            self._set_waiting(job_id, registration, True)
        except BaseException:
            with self._lock:
                if self._pending.get(job_id) is request:
                    self._pending.pop(job_id, None)
            raise

        with self._lock:
            publish = (
                self._registrations.get(job_id) is registration
                and self._pending.get(job_id) is request
            )
            if publish:
                request._published = True
        if not publish:
            self._set_waiting(job_id, registration, False, best_effort=True)
            raise AutomationError(
                "BRIDGE_JOB_NOT_REGISTERED",
                "Challenge bridge is not registered for this job.",
            )

        if _on_published is not None:
            _on_published(request)

        notifier = self.notifier
        if notifier is not None:
            notice = ChallengeNotice(
                job_id=job_id,
                chat_id=registration.chat_id,
                user_id=registration.user_id,
                prompt=prompt,
                kind=normalized_kind,
                screenshot_path=path,
                callback_data=f"bridge_cancel:{job_id}",
            )
            try:
                notifier(notice)
            except Exception:
                # Notification delivery is external and must not kill the worker.
                pass
        return request

    def resolve(
        self,
        job_id: str,
        chat_id: int,
        user_id: int,
        answer: str,
    ) -> bool:
        with self._lock:
            registration = self._authorized_registration(job_id, chat_id, user_id)
            request = self._pending.get(job_id)
            if registration is None or request is None or not request._published:
                return False
            normalized_answer = _validate_answer(request.kind, answer)
            self._set_waiting(job_id, registration, False)
            self._pending.pop(job_id, None)
            request.answer = normalized_answer
            request._event.set()
        return True

    def cancel(self, job_id: str, chat_id: int, user_id: int) -> bool:
        with self._lock:
            registration = self._authorized_registration(job_id, chat_id, user_id)
            request = self._pending.get(job_id)
            if registration is None or request is None or not request._published:
                return False
            try:
                self._set_waiting(
                    job_id,
                    registration,
                    False,
                    best_effort=True,
                )
            finally:
                self._pending.pop(job_id, None)
                request.cancelled = True
                request._event.set()
        return True

    def pending_for_owner(self, chat_id: int, user_id: int) -> BridgeRequest | None:
        with self._lock:
            owned = (
                request
                for request in self._pending.values()
                if request._published
                and request.chat_id == chat_id
                and request.user_id == user_id
            )
            return min(owned, key=lambda request: request.created_at, default=None)

    def cleanup_job(self, job_id: str) -> bool:
        with self._lock:
            registration = self._registrations.pop(job_id, None)
            request = self._pending.pop(job_id, None)
            if request is not None:
                if registration is not None:
                    self._set_waiting(job_id, registration, False, best_effort=True)
                request.cancelled = True
                request._event.set()
        return registration is not None

    def _timeout(self, request: BridgeRequest) -> None:
        with self._lock:
            if self._pending.get(request.job_id) is not request:
                return
            self._pending.pop(request.job_id, None)
            registration = self._registrations.get(request.job_id)
            if registration is not None:
                self._set_waiting(
                    request.job_id, registration, False, best_effort=True
                )
            request.timed_out = True
            request._event.set()

    def _authorized_registration(
        self, job_id: str, chat_id: int, user_id: int
    ) -> _Registration | None:
        registration = self._registrations.get(job_id)
        if registration is None:
            return None
        if registration.chat_id != chat_id or registration.user_id != user_id:
            return None
        return registration

    def _set_waiting(
        self,
        job_id: str,
        registration: _Registration,
        waiting: bool,
        *,
        best_effort: bool = False,
    ) -> None:
        target = registration.job_context
        try:
            if target is not None:
                target.set_waiting_input(waiting)
            elif self.job_manager is not None:
                self.job_manager._set_waiting_input(job_id, waiting)
        except Exception:
            if not best_effort:
                raise


def _validate_answer(kind: str, answer: str) -> str:
    value = str(answer).strip()
    valid = True
    message = "Challenge response is invalid."
    if kind == "otp":
        valid = _OTP_RE.fullmatch(value) is not None
        message = "OTP must contain 4 to 10 digits."
    elif kind == "phone":
        valid = _PHONE_RE.fullmatch(value) is not None
        message = "Phone number must contain 6 to 24 valid characters."
    elif kind == "captcha":
        valid = value.casefold() == "ok"
        message = "Reply with OK after completing the CAPTCHA."
        if valid:
            value = "ok"
    if not valid:
        raise AutomationError("INVALID_CHALLENGE_INPUT", message)
    return value
