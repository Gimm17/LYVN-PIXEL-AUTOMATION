from unittest.mock import MagicMock

import pyotp

import services.google_login as gl


def _driver_already_logged_in():
    d = MagicMock()
    d.current_url = "https://myaccount.google.com/"
    return d


def test_skip_when_session_valid():
    driver = _driver_already_logged_in()
    assert gl.is_logged_in(driver) is True


def test_not_logged_in_redirects_to_accounts():
    d = MagicMock()
    type(d).current_url = "https://accounts.google.com/something"
    assert gl.is_logged_in(d) is False


def test_totp_code_generation():
    secret = pyotp.random_base32()
    code = gl.totp_code(secret)
    assert len(code) == 6 and code.isdigit()


def test_classify_challenge():
    assert gl.classify_page("Verifikasi nomor telepon Anda", "input[type=tel]") == "phone"
    assert gl.classify_page("Enter the code", "input[name=code]") == "otp"
    assert gl.classify_page("Confirm you're not a robot", "iframe[src*=recaptcha]") == "captcha"
    assert gl.classify_page("Was this you? New sign-in on Pixel", "") == "alert"
    assert gl.classify_page("Selamat datang", "div[role=banner]") == "none"


def test_classify_captcha_beats_other_kinds():
    # halaman phone yang mengandung recaptcha harus terdeteksi captcha dulu
    assert gl.classify_page("Verifikasi nomor Anda", "iframe recaptcha") == "captcha"


def test_classify_sms_otp_page_beats_phone():
    # halaman OTP SMS Indonesia memuat 'kode' DAN 'nomor' → harus otp, bukan phone
    assert gl.classify_page("Masukkan kode yang dikirim ke nomor Anda", "") == "otp"
    assert gl.classify_page("Enter the code sent to your phone", "") == "otp"
