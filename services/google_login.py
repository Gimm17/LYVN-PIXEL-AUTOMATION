"""Login Google: cookie-bypass → email → password → TOTP; deteksi challenge."""
import logging
import time
from urllib.parse import urlsplit

import pyotp

import config
from core.errors import AutomationError
from services.browser_waits import click_first, wait_for_any, wait_for_transition
from services.captcha_bridge import CaptchaBridge

log = logging.getLogger(__name__)

LOGIN_SELECTORS = config.LOGIN_SELECTORS


class GoogleLoginError(Exception):
    """Deprecated compatibility exception; login now raises AutomationError."""

    pass


_ACCOUNT_ORIGINS = {"myaccount.google.com"}
_ACCOUNT_MARKERS = (
    "manage your google account",
    "kelola akun google anda",
    "personal info",
    "data & privacy",
    "data dan privasi",
)
_INVALID_CREDENTIAL_MARKERS = (
    "wrong password",
    "incorrect password",
    "couldn't find your google account",
    "could not find your google account",
    "enter a valid email",
    "password salah",
    "akun google tidak ditemukan",
    "email atau nomor telepon tidak valid",
)
_NETWORK_ERROR_PREFIXES = (
    "chrome-error://",
    "edge-error://",
    "about:neterror",
    "about:network-error",
)


def _is_network_error_url(url: str) -> bool:
    lowered = (url or "").strip().lower()
    return lowered.startswith(_NETWORK_ERROR_PREFIXES) or "chromewebdata" in lowered


def is_logged_in(driver) -> bool:
    """Require an account marker on an explicitly allowed Google origin."""
    try:
        current_url = driver.current_url
        if _is_network_error_url(current_url):
            return False
        parsed = urlsplit(current_url)
        if parsed.scheme != "https" or parsed.hostname not in _ACCOUNT_ORIGINS:
            return False
        page_text = _safe_body(driver)["text"].lower()
        return any(marker in page_text for marker in _ACCOUNT_MARKERS)
    except Exception:
        return False


def totp_code(secret: str) -> str:
    return pyotp.TOTP(secret).now()


def classify_page(page_text: str, page_html_snippet: str = "") -> str:
    """Klasifikasi challenge dari teks halaman. Urutan cek penting:
    captcha → alert → otp → phone (halaman OTP SMS ID memuat 'kode' DAN 'nomor',
    jadi otp wajib dicek sebelum phone)."""
    t = page_text.lower()
    if "recaptcha" in page_html_snippet or "robot" in t:
        return "captcha"
    if any(marker in t for marker in (
        "check your phone",
        "tap yes",
        "google prompt",
        "periksa ponsel",
        "ketuk ya",
    )):
        return "google_prompt"
    if "was this you" in t or "new sign-in" in t or "aktivitas baru" in t:
        return "alert"
    if "kode" in t or ("code" in t and ("enter" in t or "verif" in t)):
        return "otp"
    if "nomor" in t or ("phone" in t and ("verif" in t or "enter" in t)):
        return "phone"
    return "none"


def approve_security_alert(driver) -> bool:
    """Auto-approve 'Was this you?' (pola pixel10): klik tombol Yes/It's me."""
    for css in ('span', 'div[role="button"]'):
        for el in driver.find_elements("css selector", css):
            try:
                label = (el.text or "").lower()
                if any(w in label for w in ("yes, it was me", "it was me",
                                            "ya, ini saya")) or label.strip() == "yes":
                    el.click()
                    time.sleep(2)
                    return True
            except Exception:
                continue
    return False


def login(
    driver,
    email: str,
    password_bytes,
    totp_secret: str = "",
    bridge: CaptchaBridge | None = None,
    headless: bool = True,
) -> None:
    """Login ke akun Google. password_bytes: str | bytes | bytearray
    (bila bytearray, di-wipe pemanggil setelah dipakai)."""
    if is_logged_in(driver):
        log.info("Sesi persisten aktif untuk %s — skip kredensial", email)
        return

    previous_url = getattr(driver, "current_url", "")
    driver.get(config.MYACCOUNT_URL)
    wait_for_transition(driver, previous_url, [], timeout=2.0)
    if is_logged_in(driver):
        log.info("Sesi persisten aktif — skip kredensial")
        return

    driver.get(config.LOGIN_URL)

    email_element = _wait_for(driver, LOGIN_SELECTORS["email_input"])
    email_element.send_keys(email)
    previous_url = getattr(driver, "current_url", "")
    _click(driver, LOGIN_SELECTORS["email_next"])
    wait_for_transition(
        driver,
        previous_url,
        [LOGIN_SELECTORS["password_input"]],
        timeout=10.0,
    )
    _raise_if_terminal_login_error(driver)

    pwd_el = _wait_for(driver, LOGIN_SELECTORS["password_input"])
    pwd_el.send_keys(password_bytes.decode() if not isinstance(password_bytes, str)
                     else password_bytes)
    previous_url = getattr(driver, "current_url", "")
    _click(driver, LOGIN_SELECTORS["password_next"])
    wait_for_transition(
        driver,
        previous_url,
        [LOGIN_SELECTORS["totp_input"]],
        timeout=2.0,
    )
    _raise_if_terminal_login_error(driver)

    pin = wait_for_any(
        driver,
        LOGIN_SELECTORS["totp_input"],
        timeout=0.0,
        required=False,
    )
    page_text = _safe_body(driver)["text"].lower()
    totp_requested = pin is not None or any(
        marker in page_text
        for marker in ("authenticator app", "google authenticator", "totp")
    )
    if totp_requested and not totp_secret:
        raise AutomationError(
            "TOTP_REQUIRED",
            "Akun memerlukan kode TOTP, tetapi secret TOTP belum tersedia.",
        )
    if pin is not None:
        pin.send_keys(totp_code(totp_secret))
        previous_url = getattr(driver, "current_url", "")
        _click(driver, LOGIN_SELECTORS["totp_next"])
        wait_for_transition(driver, previous_url, [], timeout=4.0)
        _raise_if_terminal_login_error(driver)

    resolve_challenges(driver, bridge, headless=headless)
    _raise_if_terminal_login_error(driver)

    if is_logged_in(driver):
        return
    raise AutomationError(
        "LOGIN_STATE_UNKNOWN",
        "Status login Google tidak dapat dipastikan.",
    )


def _raise_if_terminal_login_error(driver) -> None:
    current_url = getattr(driver, "current_url", "")
    if _is_network_error_url(current_url):
        raise AutomationError(
            "NETWORK_FAILURE",
            "Halaman login gagal dimuat karena gangguan jaringan.",
            retryable=True,
            penalize_proxy=True,
        )
    page_text = _safe_body(driver)["text"].lower()
    if any(marker in page_text for marker in _INVALID_CREDENTIAL_MARKERS):
        raise AutomationError(
            "INVALID_CREDENTIALS",
            "Kredensial Google ditolak.",
        )


def resolve_challenges(
    driver,
    bridge: CaptchaBridge | None,
    *,
    headless: bool = True,
) -> None:
    """Tangani challenge post-password via captcha_bridge (maks 5 ronde)."""
    for _ in range(5):
        _raise_if_terminal_login_error(driver)
        body = _safe_body(driver)
        kind = classify_page(body.get("text", ""), body.get("html", ""))
        if kind == "none":
            return
        if kind == "alert":
            approve_security_alert(driver)   # auto-approve, tanpa tanya user
            continue
        if kind == "google_prompt":
            if bridge is None:
                raise AutomationError(
                    "CHALLENGE_INPUT_REQUIRED",
                    "Google Prompt memerlukan konfirmasi operator.",
                )
            req = bridge.request(
                "Google meminta konfirmasi di ponsel. Tekan 'Yes, it's me' "
                "di aplikasi Google, lalu kirim OK.",
                kind="google_prompt",
            )
            if req.timed_out or req.cancelled or not req.answer:
                raise AutomationError(
                    "CHALLENGE_TIMEOUT",
                    "Google Prompt tidak dikonfirmasi sebelum batas waktu.",
                )
            continue
        if kind == "captcha":
            if headless:
                raise AutomationError(
                    "CAPTCHA_REQUIRES_VISIBLE_BROWSER",
                    "CAPTCHA memerlukan browser terlihat. Ulangi dengan HEADLESS=0.",
                )
            if bridge is None:
                raise AutomationError(
                    "CHALLENGE_INPUT_REQUIRED",
                    "Challenge Google memerlukan input operator.",
                )
            req = bridge.request("Google menampilkan CAPTCHA. Selesaikan di jendela "
                                 "Chrome (headless=0) lalu ketik 'ok' jika sudah.", kind="captcha")
            if req.timed_out or req.cancelled or not req.answer:
                raise AutomationError(
                    "CHALLENGE_TIMEOUT",
                    "Challenge Google tidak diselesaikan sebelum batas waktu.",
                )
            continue
        if bridge is None:
            raise AutomationError(
                "CHALLENGE_INPUT_REQUIRED",
                "Challenge Google memerlukan input operator.",
            )
        req = bridge.request(f"Google minta {kind}. Ketik jawabannya.", kind=kind)
        if req.timed_out or req.cancelled or not req.answer:
            raise AutomationError(
                "CHALLENGE_TIMEOUT",
                "Challenge Google tidak diselesaikan sebelum batas waktu.",
            )
        challenge_selector = config.SIGNUP_SELECTORS.get(
            f"{kind}_input", LOGIN_SELECTORS["totp_input"])
        el = _wait_for(driver, challenge_selector)
        el.clear()
        el.send_keys(req.answer)
        previous_url = getattr(driver, "current_url", "")
        from selenium.webdriver.common.keys import Keys
        el.send_keys(Keys.ENTER)
        next_markers = [
            config.SIGNUP_SELECTORS[f"{next_kind}_input"]
            for next_kind in ("phone", "otp")
            if next_kind != kind
        ]
        wait_for_transition(
            driver,
            previous_url,
            next_markers,
            timeout=10.0,
            disappear_markers=challenge_selector,
        )
    raise AutomationError(
        "LOGIN_STATE_UNKNOWN",
        "Status login Google tidak dapat dipastikan.",
    )


def _resolve_challenges(
    driver,
    bridge: CaptchaBridge | None,
    headless: bool = True,
) -> None:
    """Compatibility wrapper for callers using the old private name."""
    resolve_challenges(driver, bridge, headless=headless)


def _safe_body(driver) -> dict:
    try:
        return {
            "text": driver.find_element("tag name", "body").text[:2000],
            "html": driver.page_source[:20000].lower(),
        }
    except Exception:
        return {"text": "", "html": ""}


def _wait_for(driver, css_group: str, timeout: float = 10.0):
    return wait_for_any(driver, css_group, timeout)


def _click(driver, css_group: str, timeout: float = 10.0) -> None:
    click_first(driver, css_group, timeout)
