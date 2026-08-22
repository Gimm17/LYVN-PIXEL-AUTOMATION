import threading
import time

from services.captcha_bridge import BridgeRequest, CaptchaBridge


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
    br.resolve("123")
    t.join(timeout=2)
