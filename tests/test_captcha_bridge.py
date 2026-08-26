import threading
import time

import pytest

from core.errors import AutomationError
from services.captcha_bridge import BridgeRequest, CaptchaBridge
from services.bridge_registry import BridgeRegistry


def test_wait_resolved_by_answer():
    br = CaptchaBridge(timeout_seconds=2)

    def answerer():
        time.sleep(0.05)
        br.resolve("081234567890")

    threading.Thread(target=answerer).start()
    req = br.request("Kirim nomor HP", kind="phone")
    assert isinstance(req, BridgeRequest)
    assert req.answer == "081234567890"
    assert req.cancelled is False


def test_wait_timeout_marks_expired():
    br = CaptchaBridge(timeout_seconds=0.2)
    req = br.request("Tunggu", kind="captcha")
    assert req.timed_out is True


def test_cancelled_by_user():
    br = CaptchaBridge(timeout_seconds=2)

    def canceller():
        # Tunggu sampai request benar-benar terdaftar agar tidak race
        # (cancel() sebelum request() terdaftar akan return False).
        deadline = time.time() + 2
        while time.time() < deadline and br.pending_kind != "otp":
            time.sleep(0.01)
        br.cancel()

    threading.Thread(target=canceller).start()
    req = br.request("Batal", kind="otp")
    assert req.cancelled is True
    assert req.timed_out is False


def test_resolve_without_pending_returns_false():
    br = CaptchaBridge(timeout_seconds=1)
    assert br.resolve("x") is False
    assert br.cancel() is False


def test_pending_kind_visible_while_waiting():
    br = CaptchaBridge(timeout_seconds=2)
    seen = {}

    def waiter():
        seen["kind"] = None
        req = br.request("p", kind="phone")
        seen["req"] = req

    t = threading.Thread(target=waiter, daemon=True)
    t.start()
    time.sleep(0.1)
    assert br.pending_kind == "phone"
    br.resolve("123456")
    t.join(timeout=2)


def test_adapter_delegates_to_a_registered_job_bridge():
    registry = BridgeRegistry(timeout_seconds=2)
    registry.register("job-1", 10, 20)
    bridge = CaptchaBridge(registry=registry, job_id="job-1")
    seen = {}

    def waiter():
        seen["request"] = bridge.request("OTP", kind="otp")

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    deadline = time.time() + 2
    while time.time() < deadline and registry.pending_for_owner(10, 20) is None:
        time.sleep(0.01)

    assert registry.resolve("job-1", 10, 20, "123456") is True
    thread.join(timeout=2)
    assert seen["request"].answer == "123456"


def test_managed_adapter_propagates_job_cancellation_checks():
    class CancelledContext:
        def raise_if_cancelled(self):
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", 10, 20)
    bridge = CaptchaBridge(
        registry=registry,
        job_id="job-1",
        job_context=CancelledContext(),
    )

    with pytest.raises(AutomationError) as exc_info:
        bridge.raise_if_cancelled()

    assert exc_info.value.code == "JOB_CANCELLED"


def test_legacy_notifier_assignment_remains_compatible():
    notices = []
    bridge = CaptchaBridge(timeout_seconds=0.01)
    bridge._notify = lambda prompt, kind: notices.append((prompt, kind))

    bridge.request("Complete CAPTCHA", kind="captcha")

    assert notices == [("Complete CAPTCHA", "captcha")]


def test_immediate_notifier_can_resolve_published_request():
    outcomes = []
    bridge = None

    def notify(prompt, kind):
        outcomes.append(bridge.resolve("123456"))

    bridge = CaptchaBridge(timeout_seconds=0.05, notify=notify)

    request = bridge.request("OTP", kind="otp")

    assert outcomes == [True]
    assert request.answer == "123456"
    assert request.timed_out is False
