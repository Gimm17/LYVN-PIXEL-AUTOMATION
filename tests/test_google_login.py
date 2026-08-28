from types import SimpleNamespace
from unittest.mock import MagicMock

import pyotp
import pytest

import services.google_login as gl
from core.errors import AutomationError
from services.browser_waits import wait_for_any
from tests.fakes import FakeDriver


def _driver_already_logged_in():
    return FakeDriver(
        url="https://myaccount.google.com/",
        body="Manage your Google Account",
    )


def test_skip_when_session_valid():
    driver = _driver_already_logged_in()
    assert gl.is_logged_in(driver) is True


def test_not_logged_in_redirects_to_accounts():
    d = FakeDriver(
        url="https://accounts.google.com/something",
        body="Sign in",
    )
    assert gl.is_logged_in(d) is False


def test_chrome_error_page_is_not_logged_in():
    driver = FakeDriver(url="chrome-error://chromewebdata/", body="")

    assert gl.is_logged_in(driver) is False


def test_unexpected_external_origin_is_not_logged_in():
    driver = FakeDriver(url="https://example.com/", body="Welcome")

    assert gl.is_logged_in(driver) is False


def test_google_account_page_with_account_marker_is_logged_in():
    driver = FakeDriver(
        url="https://myaccount.google.com/",
        body="Manage your Google Account",
    )

    assert gl.is_logged_in(driver) is True


def test_totp_code_generation():
    secret = pyotp.random_base32()
    code = gl.totp_code(secret)
    assert len(code) == 6 and code.isdigit()


def test_email_selector_finds_current_google_identifier_input():
    """Google currently renders the identifier control as type=text."""
    identifier = MagicMock()
    driver = FakeDriver(elements={"#identifierId": [identifier]})

    found = gl._wait_for(driver, gl.LOGIN_SELECTORS["email_input"], timeout=0)

    assert found is identifier


def test_password_selector_ignores_hidden_password_on_identifier_page():
    """Google renders a hidden password decoy before password navigation."""
    hidden_password = MagicMock()
    driver = FakeDriver(elements={'input[type="password"]': [hidden_password]})

    found = wait_for_any(
        driver,
        gl.LOGIN_SELECTORS["password_input"],
        timeout=0,
        required=False,
    )

    assert found is None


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


def test_headless_captcha_raises_explicit_error():
    driver = FakeDriver(
        elements={"body": [SimpleNamespace(text="Confirm you're not a robot")]},
        url="https://accounts.google.com/challenge/recaptcha",
        body="Confirm you're not a robot",
    )
    driver.page_source = "<iframe src='recaptcha'></iframe>"

    with pytest.raises(AutomationError) as exc_info:
        gl.resolve_challenges(driver, bridge=MagicMock(), headless=True)

    assert exc_info.value.code == "CAPTCHA_REQUIRES_VISIBLE_BROWSER"
    assert "HEADLESS=0" in exc_info.value.public_message


def test_challenge_timeout_has_structured_error():
    driver = FakeDriver(
        url="https://accounts.google.com/challenge/recaptcha",
        body="Confirm you're not a robot",
    )
    driver.page_source = "<iframe src='recaptcha'></iframe>"
    bridge = MagicMock()
    bridge.request.return_value = SimpleNamespace(
        timed_out=True,
        cancelled=False,
        answer="",
    )

    with pytest.raises(AutomationError) as exc_info:
        gl.resolve_challenges(driver, bridge=bridge, headless=False)

    assert exc_info.value.code == "CHALLENGE_TIMEOUT"


def test_network_error_url_has_structured_error():
    driver = FakeDriver(url="chrome-error://chromewebdata/", body="")

    with pytest.raises(AutomationError) as exc_info:
        gl.resolve_challenges(driver, bridge=None, headless=False)

    assert exc_info.value.code == "NETWORK_FAILURE"
    assert exc_info.value.retryable is True


class _DelayedChallengeElement:
    def __init__(self, driver):
        self.driver = driver
        self.values = []

    def clear(self):
        pass

    def send_keys(self, value):
        self.values.append(value)
        if value == "\ue007":
            self.driver.submitted = True


class _DelayedChallengeDriver(FakeDriver):
    def __init__(self, kind: str, body: str):
        super().__init__(
            url=f"https://accounts.google.com/challenge/{kind}",
            body=body,
        )
        selector_group = gl.config.SIGNUP_SELECTORS[f"{kind}_input"]
        self.active_selector = selector_group.split(",")[0].strip()
        self.element = _DelayedChallengeElement(self)
        self.submitted = False
        self.transition_checks = 0

    def find_elements(self, by, selector):
        if selector != self.active_selector:
            return []
        if not self.submitted:
            return [self.element]
        self.transition_checks += 1
        if self.transition_checks < 6:
            return [self.element]
        self.body = "Continue"
        return []


class _AnsweringBridge:
    def __init__(self, answer: str):
        self.answer = answer
        self.requests = []

    def request(self, prompt: str, kind: str):
        self.requests.append(kind)
        return SimpleNamespace(
            timed_out=False,
            cancelled=False,
            answer=self.answer,
        )


class _GooglePromptBridge:
    def __init__(self, driver):
        self.driver = driver
        self.requests = []

    def request(self, prompt: str, kind: str):
        self.requests.append((prompt, kind))
        self.driver.body = "Continue"
        return SimpleNamespace(
            timed_out=False,
            cancelled=False,
            answer="OK",
        )


def test_google_prompt_waits_for_operator_confirmation():
    driver = FakeDriver(
        url="https://accounts.google.com/challenge/dp",
        body="Check your phone and tap Yes to verify it is you",
    )
    bridge = _GooglePromptBridge(driver)

    gl.resolve_challenges(driver, bridge=bridge, headless=False)

    assert bridge.requests[0][1] == "google_prompt"
    assert "ponsel" in bridge.requests[0][0].lower()


def test_delayed_otp_transition_does_not_repeat_operator_prompt():
    driver = _DelayedChallengeDriver("otp", "Enter the code")
    bridge = _AnsweringBridge("123456")

    gl.resolve_challenges(driver, bridge=bridge, headless=False)

    assert bridge.requests == ["otp"]
    assert driver.element.values == ["123456", "\ue007"]


def test_delayed_phone_transition_does_not_repeat_operator_prompt():
    driver = _DelayedChallengeDriver("phone", "Enter your phone number")
    bridge = _AnsweringBridge("+62 81234567890")

    gl.resolve_challenges(driver, bridge=bridge, headless=False)

    assert bridge.requests == ["phone"]
    assert driver.element.values == ["+62 81234567890", "\ue007"]


class _LoginDriver(FakeDriver):
    def get(self, url):
        self.current_url = url


def _login_driver(body: str, *, include_totp: bool = False):
    email_input = MagicMock()
    password_input = MagicMock()
    elements = {
        gl.LOGIN_SELECTORS["email_next"]: [MagicMock()],
        gl.LOGIN_SELECTORS["password_next"]: [MagicMock()],
    }
    for selector in gl.LOGIN_SELECTORS["email_input"].split(","):
        elements[selector.strip()] = [email_input]
    for selector in gl.LOGIN_SELECTORS["password_input"].split(","):
        elements[selector.strip()] = [password_input]
    if include_totp:
        elements[gl.LOGIN_SELECTORS["totp_input"]] = [MagicMock()]
    return _LoginDriver(elements=elements, body=body)


def test_invalid_credentials_raise_sanitized_structured_error():
    driver = _login_driver("Wrong password. Try again.")

    with pytest.raises(AutomationError) as exc_info:
        gl.login(driver, "person@example.com", "secret", headless=False)

    assert exc_info.value.code == "INVALID_CREDENTIALS"
    assert "person@example.com" not in exc_info.value.public_message
    assert "?" not in exc_info.value.public_message


def test_missing_totp_secret_raises_explicit_error():
    driver = _login_driver(
        "Enter the code from your authenticator app",
        include_totp=True,
    )

    with pytest.raises(AutomationError) as exc_info:
        gl.login(driver, "person@example.com", "secret", headless=False)

    assert exc_info.value.code == "TOTP_REQUIRED"


def test_unknown_post_login_state_has_structured_error():
    driver = _login_driver("Sign in")

    with pytest.raises(AutomationError) as exc_info:
        gl.login(driver, "person@example.com", "secret", headless=False)

    assert exc_info.value.code == "LOGIN_STATE_UNKNOWN"
