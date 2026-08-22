"""Pendaftaran akun Google otomatis dengan fallback input manual via Telegram.

Setiap state disimpan ke AccountStore agar /resume bisa lanjut dari titik gagal.
"""
import logging
import random
import secrets
import string
import time
from enum import Enum

import config
from core.store import AccountStore
from services.captcha_bridge import CaptchaBridge
from services.google_login import _click, _safe_body, _wait_for
from services.google_login import classify_page

log = logging.getLogger(__name__)


class SignupState(str, Enum):
    NAMES = "names"
    BIRTH_GENDER = "birth_gender"
    GMAIL_CHOICE = "gmail_choice"
    USERNAME_PICK = "username_pick"
    PASSWORD = "password"
    PHONE_CHALLENGE = "phone_challenge"
    OTP_CHALLENGE = "otp_challenge"
    RECOVERY_OPTIONAL = "recovery_optional"
    DONE = "done"
    FAILED = "failed"

    @classmethod
    def all_states(cls):
        return list(cls)


def generate_username(first: str, last: str) -> str:
    base = f"{first}.{last}".lower().replace(" ", "")
    suffix = random.randint(10, 9999)
    return f"{base}{suffix}"[:30]


def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.isdigit() for c in pw) and any(c.isupper() for c in pw)
                and any(c.islower() for c in pw)):
            return pw


def generate_birth() -> tuple[int, int, int]:
    return random.randint(1985, 2003), random.randint(1, 12), random.randint(1, 28)


_FIRST_NAMES = ["Budi", "Siti", "Andi", "Rina", "Dewi", "Agus"]
_LAST_NAMES = ["Santoso", "Wijaya", "Putri", "Pratama", "Lestari"]


class AccountCreator:
    def __init__(self, driver, store: AccountStore, bridge: CaptchaBridge):
        self.driver = driver
        self.store = store
        self.bridge = bridge

    def run(self, email_hint: str | None = None) -> dict:
        """Jalankan seluruh flow signup. Return dict {email, state, status}."""
        profile = {
            "first": random.choice(_FIRST_NAMES),
            "last": random.choice(_LAST_NAMES),
        }
        year, month, day = generate_birth()
        username = email_hint or generate_username(profile["first"], profile["last"])
        email = username if "@" in username else username + "@gmail.com"
        password = generate_password()

        self.driver.get(config.SIGNUP_URL)
        time.sleep(3)

        steps = [
            (SignupState.NAMES, lambda: self._fill_names(profile)),
            (SignupState.BIRTH_GENDER, lambda: self._fill_birth(year, month, day)),
            (SignupState.GMAIL_CHOICE, self._choose_create_gmail),
            (SignupState.USERNAME_PICK, lambda: self._fill_username(username)),
            (SignupState.PASSWORD, lambda: self._fill_password(password)),
            (SignupState.PHONE_CHALLENGE, self._handle_phone),
            (SignupState.OTP_CHALLENGE, self._handle_otp),
            (SignupState.RECOVERY_OPTIONAL, self._skip_recovery),
        ]
        for state, fn in steps:
            self.store.upsert(email, {"signup_state": state.value})
            ok = fn()
            if not ok:
                self.store.upsert(email, {
                    "password": password,
                    "status": "incomplete", "signup_state": state.value})
                return {"email": email, "state": state.value, "status": "incomplete"}
            time.sleep(random.uniform(*config.STEP_DELAY_RANGE))

        self.store.upsert(email, {
            "password": password, "status": "created",
            "signup_state": SignupState.DONE.value,
            "first_name": profile["first"], "last_name": profile["last"],
            "birth_year": year, "birth_month": month, "birth_day": day,
        })
        return {"email": email, "state": SignupState.DONE.value, "status": "created"}

    # --- step implementations (return True bila sukses) ---

    def _type(self, css_group: str, text: str) -> bool:
        try:
            el = _wait_for(self.driver, css_group)
            el.clear()
            el.send_keys(text)
            return True
        except Exception as e:
            log.warning("type gagal %s: %s", css_group, e)
            return False

    def _fill_names(self, profile: dict) -> bool:
        ok = self._type(config.SIGNUP_SELECTORS["first_name"], profile["first"])
        ok = self._type(config.SIGNUP_SELECTORS["last_name"], profile["last"]) and ok
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(2)
        return ok

    def _fill_birth(self, y: int, m: int, d: int) -> bool:
        ok = self._type(config.SIGNUP_SELECTORS["day"], str(d))
        ok = self._type(config.SIGNUP_SELECTORS["year"], str(y)) and ok
        try:  # month & gender adalah <select>
            from selenium.webdriver.support.ui import Select
            Select(_wait_for(self.driver, config.SIGNUP_SELECTORS["month"].split(",")[0])
                   ).select_by_value(str(m))
            Select(_wait_for(self.driver, config.SIGNUP_SELECTORS["gender"].split(",")[0])
                   ).select_by_index(random.randint(1, 2))
        except Exception as e:
            log.warning("select birth/gender gagal: %s", e)
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(2)
        return ok

    def _choose_create_gmail(self) -> bool:
        els = self.driver.find_elements(
            "css selector", config.SIGNUP_SELECTORS["gmail_radio_create"])
        if els:
            els[0].click()
            time.sleep(1)
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(2)
        return True

    def _fill_username(self, username: str) -> bool:
        typed = self._type(config.SIGNUP_SELECTORS["username_input"], username)
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(3)
        text = _safe_body(self.driver)["text"].lower()
        if "username" in text and ("taken" in text or "sudah digunakan" in text):
            return False  # caller bisa retry dengan hint baru
        return typed

    def _fill_password(self, password: str) -> bool:
        ok = self._type(config.SIGNUP_SELECTORS["password_input"], password)
        ok = self._type(config.SIGNUP_SELECTORS["password_confirm"], password) and ok
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(3)
        return ok

    def _ask_via_bridge(self, prompt: str, kind: str) -> str | None:
        req = self.bridge.request(prompt, kind=kind)
        if req.timed_out or req.cancelled or not req.answer:
            return None
        return req.answer

    def _handle_phone(self) -> bool:
        body = _safe_body(self.driver)
        skip = self.driver.find_elements(
            "css selector", config.SIGNUP_SELECTORS["skip_button"])
        kind = classify_page(body["text"], body["html"])
        if kind != "phone" and skip:
            skip[0].click(); time.sleep(2); return True
        answer = self._ask_via_bridge(
            "Google minta NOMOR HP untuk verifikasi. Ketik nomor (contoh: 081234567890):",
            kind="phone")
        if not answer:
            return False
        self._type(config.SIGNUP_SELECTORS["phone_input"], answer)
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(3)
        return True

    def _handle_otp(self) -> bool:
        body = _safe_body(self.driver)
        skip = self.driver.find_elements(
            "css selector", config.SIGNUP_SELECTORS["skip_button"])
        kind = classify_page(body["text"], body["html"])
        if kind != "otp" and skip:
            # halaman tidak meminta OTP & bisa dilewati — jangan blokir 5 menit
            skip[0].click(); time.sleep(2); return True
        if kind != "otp":
            return True   # tidak ada permintaan OTP di halaman ini
        answer = self._ask_via_bridge(
            "Google mengirim KODE OTP SMS. Ketik kode (6 digit):", kind="otp")
        if not answer:
            return False
        self._type(config.SIGNUP_SELECTORS["otp_input"], answer)
        _click(self.driver, config.SIGNUP_SELECTORS["next_button"])
        time.sleep(3)
        return True

    def _skip_recovery(self) -> bool:
        skip = self.driver.find_elements(
            "css selector", config.SIGNUP_SELECTORS["skip_button"])
        if skip:
            skip[0].click(); time.sleep(2); return True
        agree = self.driver.find_elements(
            "css selector", config.SIGNUP_SELECTORS["yes_enroll"])
        if agree:
            agree[0].click(); time.sleep(2)
        return True
