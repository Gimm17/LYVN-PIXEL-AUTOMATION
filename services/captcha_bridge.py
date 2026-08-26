"""Internal compatibility adapter for the job-scoped challenge registry.

New code should register a job with :class:`BridgeRegistry` and use the
registry directly. ``CaptchaBridge`` temporarily preserves the blocking API
used by the current login and signup services while Task 10 migrates callers.
"""
from __future__ import annotations

import threading
from pathlib import Path
from uuid import uuid4

from services.bridge_registry import BridgeRegistry, BridgeRequest, ChallengeNotice

__all__ = ["BridgeRequest", "CaptchaBridge"]


class CaptchaBridge:
    def __init__(
        self,
        timeout_seconds: int | float = 300,
        notify=None,
        *,
        registry: BridgeRegistry | None = None,
        job_id: str | None = None,
        job_context=None,
    ):
        self._notify = notify
        self._lock = threading.Lock()
        self._active: BridgeRequest | None = None
        self._job_context = job_context

        if registry is None:
            self._job_id = job_id or f"legacy-{uuid4()}"
            self._registry = BridgeRegistry(
                timeout_seconds=timeout_seconds,
                notifier=self._notify_legacy,
            )
            self._registry.register(self._job_id, chat_id=0, user_id=0)
        else:
            if not job_id:
                raise ValueError("job_id is required with a shared registry")
            self._job_id = job_id
            self._registry = registry

    def request(
        self,
        prompt: str,
        kind: str = "captcha",
        *,
        screenshot_path: str | Path | None = None,
    ) -> BridgeRequest:
        """Block until the registered job request resolves, cancels, or times out."""
        self.raise_if_cancelled()
        request = self._registry.begin(
            self._job_id,
            kind,
            prompt,
            screenshot_path=screenshot_path,
            _on_published=self._set_active,
        )
        try:
            result = request.wait()
            self.raise_if_cancelled()
            return result
        finally:
            with self._lock:
                if self._active is request:
                    self._active = None

    def raise_if_cancelled(self) -> None:
        context = self._job_context
        if context is not None:
            context.raise_if_cancelled()

    def _set_active(self, request: BridgeRequest) -> None:
        with self._lock:
            self._active = request

    def resolve(self, answer: str) -> bool:
        with self._lock:
            request = self._active
        if request is None or not request.is_pending:
            return False
        return self._registry.resolve(
            self._job_id,
            request.chat_id,
            request.user_id,
            answer,
        )

    def cancel(self) -> bool:
        with self._lock:
            request = self._active
        if request is None or not request.is_pending:
            return False
        return self._registry.cancel(
            self._job_id,
            request.chat_id,
            request.user_id,
        )

    @property
    def pending_kind(self) -> str | None:
        with self._lock:
            request = self._active
            return request.kind if request is not None and request.is_pending else None

    def _notify_legacy(self, notice: ChallengeNotice) -> None:
        notify = self._notify
        if notify is not None:
            notify(notice.prompt, notice.kind)
