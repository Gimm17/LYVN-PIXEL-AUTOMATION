"""Jembatan challenge Selenium↔Telegram.

Selenium thread memanggil request() → handler Telegram mengirim screenshot +
tombol → jawaban user dikirim lewat resolve()/cancel() → thread lanjut.
"""
import threading
from dataclasses import dataclass, field


@dataclass
class BridgeRequest:
    prompt: str
    kind: str                       # "phone" | "otp" | "captcha" | "alert"
    answer: str = ""
    cancelled: bool = False
    timed_out: bool = False
    _event: threading.Event = field(default_factory=threading.Event, repr=False)


class CaptchaBridge:
    def __init__(self, timeout_seconds: int | float = 300,
                 notify=None):
        """notify(prompt, kind): callable thread-safe yang mengirim prompt ke
        Telegram SEBELUM thread Selenium memblokir (mis. report() dari common)."""
        self.timeout_seconds = timeout_seconds
        self._notify = notify
        self._pending: BridgeRequest | None = None
        self._lock = threading.Lock()

    def request(self, prompt: str, kind: str = "captcha") -> BridgeRequest:
        """Dipanggil dari thread Selenium — BLOCKING sampai resolve/cancel/timeout."""
        req = BridgeRequest(prompt=prompt, kind=kind)
        with self._lock:
            self._pending = req
        if self._notify:
            try:
                self._notify(prompt, kind)
            except Exception:
                pass  # notifikasi gagal tidak boleh mematikan flow utama
        req._event.wait(timeout=self.timeout_seconds)
        if not req._event.is_set():
            req.timed_out = True
        with self._lock:
            if self._pending is req:
                self._pending = None
        return req

    def resolve(self, answer: str) -> bool:
        with self._lock:
            req = self._pending
            self._pending = None
        if not req:
            return False
        req.answer = answer
        req._event.set()
        return True

    def cancel(self) -> bool:
        with self._lock:
            req = self._pending
            self._pending = None
        if not req:
            return False
        req.cancelled = True
        req._event.set()
        return True

    @property
    def pending_kind(self) -> str | None:
        with self._lock:
            return self._pending.kind if self._pending else None
