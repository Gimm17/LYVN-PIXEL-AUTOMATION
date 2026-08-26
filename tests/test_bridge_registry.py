import threading
from unittest.mock import MagicMock

import pytest

from core.errors import AutomationError
from services.bridge_registry import BridgeRegistry


def test_answer_cannot_cross_chat_or_user():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", chat_id=10, user_id=20)
    request = registry.begin("job-1", "otp", "Ketik OTP")

    assert registry.resolve("job-1", 99, 20, "123456") is False
    assert registry.resolve("job-1", 10, 99, "123456") is False
    assert registry.resolve("job-1", 10, 20, "123456") is True
    assert request.wait().answer == "123456"


def test_two_jobs_have_isolated_pending_requests():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("a", 10, 20)
    registry.register("b", 11, 21)
    first = registry.begin("a", "phone", "Phone")
    second = registry.begin("b", "otp", "OTP")

    assert registry.resolve("b", 11, 21, "654321") is True
    assert second.wait().answer == "654321"
    assert first.is_pending is True


@pytest.mark.parametrize(
    ("kind", "invalid_value", "valid_value"),
    [
        ("otp", "12x4", "1234"),
        ("otp", "12345678901", "1234567890"),
        ("phone", "12345", "+62 (812) 345-678"),
        ("phone", "+62.812345", "+62 812345"),
        ("captcha", "okay", " OK "),
    ],
)
def test_invalid_input_does_not_resolve_pending_request(
    kind, invalid_value, valid_value
):
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20)
    request = registry.begin("job-1", kind, "Challenge")

    with pytest.raises(AutomationError) as exc_info:
        registry.resolve("job-1", 10, 20, invalid_value)

    assert exc_info.value.code == "INVALID_CHALLENGE_INPUT"
    assert request.is_pending is True
    assert registry.resolve("job-1", 10, 20, valid_value) is True


def test_pending_for_owner_returns_oldest_owned_request():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("first", 10, 20)
    registry.register("second", 10, 20)
    registry.register("other", 10, 21)
    first = registry.begin("first", "otp", "First")
    registry.begin("second", "otp", "Second")
    registry.begin("other", "otp", "Other")

    assert registry.pending_for_owner(10, 20) is first
    assert registry.pending_for_owner(10, 99) is None


def test_cleanup_cancels_and_signals_the_jobs_pending_request():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20)
    registry.register("job-2", 11, 21)
    removed = registry.begin("job-1", "otp", "OTP")
    retained = registry.begin("job-2", "otp", "OTP")

    assert registry.cleanup_job("job-1") is True
    assert removed.wait().cancelled is True
    assert removed.is_pending is False
    assert retained.is_pending is True
    assert registry.resolve("job-1", 10, 20, "123456") is False


@pytest.mark.parametrize(
    "transition_error",
    [
        AutomationError("JOB_CANCELLED", "Job cancelled."),
        ValueError("job state already changed"),
    ],
)
def test_cancel_wakes_request_when_job_state_transition_is_already_cancelled(
    transition_error,
):
    class CancelledJobContext:
        def set_waiting_input(self, waiting=True):
            if not waiting:
                raise transition_error

    registry = BridgeRegistry(timeout_seconds=30)
    registry.register(
        "job-1",
        10,
        20,
        job_context=CancelledJobContext(),
    )
    request = registry.begin("job-1", "otp", "OTP")

    assert registry.cancel("job-1", 10, 20) is True
    assert request.wait().cancelled is True
    assert request.is_pending is False
    assert registry.pending_for_owner(10, 20) is None


def test_challenge_updates_job_context_waiting_state():
    class RecordingJobContext:
        def __init__(self):
            self.states = []

        def set_waiting_input(self, waiting=True):
            self.states.append(waiting)

    context = RecordingJobContext()
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20, job_context=context)

    registry.begin("job-1", "otp", "OTP")
    registry.resolve("job-1", 10, 20, "123456")

    assert context.states == [True, False]


def test_challenge_notification_prefers_screenshot(tmp_path):
    screenshot = tmp_path / "challenge.png"
    screenshot.write_bytes(b"png")
    notifier = MagicMock()
    registry = BridgeRegistry(timeout_seconds=1, notifier=notifier)
    registry.register("job-1", 10, 20)

    registry.begin("job-1", "otp", "Ketik OTP", screenshot_path=screenshot)

    notifier.assert_called_once()
    notice = notifier.call_args.args[0]
    assert notice.screenshot_path == screenshot
    assert notice.callback_data == "bridge_cancel:job-1"


def test_registry_uses_job_manager_when_no_context_is_registered():
    class RecordingJobManager:
        def __init__(self):
            self.states = []

        def _set_waiting_input(self, job_id, waiting):
            self.states.append((job_id, waiting))

    manager = RecordingJobManager()
    registry = BridgeRegistry(timeout_seconds=1, job_manager=manager)
    registry.register("job-1", 10, 20)

    registry.begin("job-1", "otp", "OTP")
    registry.resolve("job-1", 10, 20, "123456")

    assert registry.job_manager is manager
    assert manager.states == [("job-1", True), ("job-1", False)]


@pytest.mark.parametrize("action", ["resolve", "cancel"])
def test_completion_does_not_wake_worker_before_job_is_running(action):
    class BlockingJobContext:
        def __init__(self):
            self.leaving_wait = threading.Event()
            self.allow_running = threading.Event()

        def set_waiting_input(self, waiting=True):
            if not waiting:
                self.leaving_wait.set()
                assert self.allow_running.wait(timeout=1)

    context = BlockingJobContext()
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20, job_context=context)
    request = registry.begin("job-1", "otp", "OTP")
    worker_returned = threading.Event()

    waiter = threading.Thread(
        target=lambda: (request.wait(), worker_returned.set()), daemon=True
    )
    def complete():
        if action == "resolve":
            registry.resolve("job-1", 10, 20, "123456")
        else:
            registry.cancel("job-1", 10, 20)

    completer = threading.Thread(target=complete, daemon=True)
    waiter.start()
    completer.start()

    assert context.leaving_wait.wait(timeout=1)
    assert worker_returned.wait(timeout=0.1) is False
    context.allow_running.set()
    completer.join(timeout=1)
    waiter.join(timeout=1)
    assert worker_returned.is_set()


def test_begin_does_not_publish_request_before_job_is_waiting():
    class BlockingJobContext:
        def __init__(self):
            self.entering_wait = threading.Event()
            self.allow_waiting = threading.Event()

        def set_waiting_input(self, waiting=True):
            if waiting:
                self.entering_wait.set()
                assert self.allow_waiting.wait(timeout=1)

    context = BlockingJobContext()
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20, job_context=context)
    begin = threading.Thread(
        target=lambda: registry.begin("job-1", "otp", "OTP"), daemon=True
    )

    begin.start()

    assert context.entering_wait.wait(timeout=1)
    assert registry.pending_for_owner(10, 20) is None
    context.allow_waiting.set()
    begin.join(timeout=1)
    assert registry.pending_for_owner(10, 20) is not None


def test_concurrent_begin_allows_exactly_one_request_per_job():
    class BlockingJobContext:
        def __init__(self):
            self.lock = threading.Lock()
            self.wait_calls = 0
            self.first_entered = threading.Event()
            self.release_first = threading.Event()

        def set_waiting_input(self, waiting=True):
            if not waiting:
                return
            with self.lock:
                self.wait_calls += 1
                call_number = self.wait_calls
            if call_number == 1:
                self.first_entered.set()
                assert self.release_first.wait(timeout=1)

    context = BlockingJobContext()
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20, job_context=context)
    successes = []
    errors = []

    def start(prompt):
        try:
            successes.append(registry.begin("job-1", "otp", prompt))
        except AutomationError as error:
            errors.append(error)

    first = threading.Thread(target=start, args=("First",), daemon=True)
    second = threading.Thread(target=start, args=("Second",), daemon=True)
    first.start()
    assert context.first_entered.wait(timeout=1)
    second.start()
    second.join(timeout=1)
    assert not second.is_alive()
    context.release_first.set()
    first.join(timeout=1)

    assert len(successes) == 1
    assert [error.code for error in errors] == ["CHALLENGE_ALREADY_PENDING"]
    assert context.wait_calls == 1
    assert registry.pending_for_owner(10, 20) is successes[0]
