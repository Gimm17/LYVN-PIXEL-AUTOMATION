"""Login Google: cookie-bypass → email → password → TOTP; deteksi challenge."""
import logging
import time

import pyotp

import config
from services.captcha_bridge import CaptchaBridge

log = logging.getLogger(__name__)

LOGIN_SELECTORS = config.LOGIN_SELECTORS


class GoogleLoginError(Exception):
    pass


def is_logged_in(driver) -> bool:
    """True bila sesi persisten masih valid (tidak diarahkan ke halaman login)."""
    try:
        driver.get(config.MYACCOUNT_URL)
        time.sleep(2)
        return "accounts.google.com" not in driver.current_url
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


def login(driver, email: str, password_bytes, totp_secret: str = "",
          bridge: CaptchaBridge | None = None) -> None:
    """Login ke akun Google. password_bytes: str | bytes | bytearray
    (bila bytearray, di-wipe pemanggil setelah dipakai)."""
    if is_logged_in(driver):
        log.info("Sesi persisten aktif untuk %s — skip kredensial", email)
        return

    driver.get(config.LOGIN_URL)
    time.sleep(3)

    driver.find_element("css selector", LOGIN_SELECTORS["email_input"]).send_keys(email)
    _click(driver, LOGIN_SELECTORS["email_next"])
    time.sleep(3)

    pwd_el = _wait_for(driver, LOGIN_SELECTORS["password_input"])
    pwd_el.send_keys(password_bytes.decode() if not isinstance(password_bytes, str)
                     else password_bytes)
    _click(driver, LOGIN_SELECTORS["password_next"])
    time.sleep(4)

    # TOTP (bila diset & diminta)
    if totp_secret:
        pins = driver.find_elements("css selector", LOGIN_SELECTORS["totp_input"])
        if pins:
            pins[0].send_keys(totp_code(totp_secret))
            _click(driver, LOGIN_SELECTORS["totp_next"])
            time.sleep(4)

    _resolve_challenges(driver, bridge)

    current = driver.current_url
    if "myaccount.google.com" in current or "accounts.google.com" not in current:
        return
    raise GoogleLoginError(f"Gagal login {email}: URL sekarang {current}")


def _resolve_challenges(driver, bridge: CaptchaBridge | None) -> None:
    """Tangani challenge post-password via captcha_bridge (maks 5 ronde)."""
    for _ in range(5):
        time.sleep(2)
        body = _safe_body(driver)
        kind = classify_page(body.get("text", ""), body.get("html", ""))
        if kind == "none":
            return
        if kind == "alert":
            approve_security_alert(driver)   # auto-approve, tanpa tanya user
            continue
        if kind == "captcha":
            # captcha tidak bisa diisi otomatis — minta user lewat bridge lalu retry
            if bridge is None:
                raise GoogleLoginError("Captcha muncul tanpa bridge tersedia")
            req = bridge.request("Google menampilkan CAPTCHA. Selesaikan di jendela "
                                 "Chrome (headless=0) lalu ketik 'ok' jika sudah.", kind="captcha")
            if req.timed_out or req.cancelled:
                raise GoogleLoginError("Captcha tidak diselesaikan")
            continue
        if bridge is None:
            raise GoogleLoginError(f"Challenge '{kind}' tanpa bridge tersedia")
        req = bridge.request(f"Google minta {kind}. Ketik jawabannya.", kind=kind)
        if req.timed_out or req.cancelled:
            raise GoogleLoginError(f"Challenge {kind} tidak diselesaikan")
        el = _wait_for(driver, config.SIGNUP_SELECTORS.get(
            f"{kind}_input", LOGIN_SELECTORS["totp_input"]))
        el.clear()
        el.send_keys(req.answer)
        from selenium.webdriver.common.keys import Keys
        el.send_keys(Keys.ENTER)
        time.sleep(3)


def _safe_body(driver) -> dict:
    try:
        return {
            "text": driver.find_element("tag name", "body").text[:2000],
            "html": driver.page_source[:20000].lower(),
        }
    except Exception:
        return {"text": "", "html": ""}


def _wait_for(driver, css_group: str, timeout: float = 10.0):
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.common.by import By
    first_css = css_group.split(",")[0].strip()
    return WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((By.CSS_SELECTOR, first_css)))


def _click(driver, css_group: str) -> None:
    for css in [c.strip() for c in css_group.split(",")]:
        els = driver.find_elements("css selector", css)
        if els:
            els[0].click()
            return
