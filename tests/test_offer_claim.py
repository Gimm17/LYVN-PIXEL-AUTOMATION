import pytest
from unittest.mock import MagicMock

from core.errors import AutomationError
from services.offer_claim import (
    claim_trial,
    find_cta_candidates,
    is_checkout_url,
    retry_claim,
    should_retry,
)


@pytest.mark.parametrize("url", [
    "https://payments.google.com/checkout/x",
    "https://one.google.com/checkout?offer=1",
    "https://one.google.com/redeem/x",
])
def test_allowed_https_checkout_urls(url):
    assert is_checkout_url(url) is True


@pytest.mark.parametrize("url", [
    "http://payments.google.com/checkout/x",
    "https://evil.test/?next=payments.google.com/checkout",
    "https://one.google.com/offers",
    "javascript:alert(1)",
])
def test_rejects_unsafe_or_non_checkout_urls(url):
    assert is_checkout_url(url) is False


def test_retry_only_when_error_is_retryable_and_attempts_remain():
    transient = AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True)
    fatal = AutomationError("INVALID_CREDENTIALS", "Login ditolak.")

    assert should_retry(transient, attempt=0, max_attempts=3) is True
    assert should_retry(transient, attempt=2, max_attempts=3) is False
    assert should_retry(fatal, attempt=0, max_attempts=3) is False


def test_last_attempt_does_not_sleep():
    errors = iter([
        AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True),
        AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True),
    ])
    sleep = MagicMock()

    def operation():
        raise next(errors)

    with pytest.raises(AutomationError):
        retry_claim(
            operation,
            max_attempts=2,
            on_error=lambda error, attempt: None,
            sleep_fn=sleep,
            delay_fn=lambda: 0,
        )

    assert sleep.call_count == 1


def test_unstructured_errors_are_not_retried():
    operation = MagicMock(side_effect=RuntimeError("driver exploded"))

    with pytest.raises(RuntimeError, match="driver exploded"):
        retry_claim(
            operation,
            max_attempts=3,
            on_error=lambda error, attempt: None,
            sleep_fn=lambda delay: None,
            delay_fn=lambda: 0,
        )

    operation.assert_called_once_with()


def test_retry_requires_at_least_one_attempt():
    with pytest.raises(ValueError, match="max_attempts"):
        retry_claim(
            lambda: "unused",
            max_attempts=0,
            on_error=lambda error, attempt: None,
            sleep_fn=lambda delay: None,
            delay_fn=lambda: 0,
        )


def test_claim_trial_converts_offer_navigation_failure(monkeypatch):
    class NavigationFailureDriver:
        def get(self, url):
            raise RuntimeError("navigation failed")

    monkeypatch.setattr("services.offer_claim._warmup", lambda driver: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(NavigationFailureDriver(), bridge=None)

    assert exc_info.value.code == "OFFER_NAVIGATION_FAILED"
    assert exc_info.value.retryable is True
    assert exc_info.value.penalize_proxy is True


def test_claim_trial_reports_no_offer_on_known_offer_pages(monkeypatch):
    class KnownPageDriver:
        current_url = ""

        def get(self, url):
            self.current_url = url

    driver = KnownPageDriver()
    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr("services.offer_claim._scan_and_click", lambda value: None)
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(driver, bridge=None)

    assert exc_info.value.code == "OFFER_NOT_FOUND"
    assert exc_info.value.retryable is False


def test_claim_trial_reports_unknown_offer_page(monkeypatch):
    class UnknownPageDriver:
        current_url = ""

        def get(self, url):
            self.current_url = "https://accounts.google.com/signin"

    driver = UnknownPageDriver()
    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr("services.offer_claim._scan_and_click", lambda value: None)
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(driver, bridge=None)

    assert exc_info.value.code == "OFFER_PAGE_UNKNOWN"


def test_claim_trial_fails_closed_on_unexpected_page_after_first_scan(monkeypatch):
    class RedirectedDriver:
        current_url = ""

        def get(self, url):
            self.current_url = url

    driver = RedirectedDriver()
    scans = 0

    def redirect_outside_offer_page(value):
        nonlocal scans
        scans += 1
        if scans == 1:
            value.current_url = "https://accounts.google.com/signin"
        return None

    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr("services.offer_claim._scan_and_click", redirect_outside_offer_page)
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(driver, bridge=None)

    assert exc_info.value.code == "OFFER_PAGE_UNKNOWN"


def test_claim_trial_rejects_discovered_unsafe_checkout_url(monkeypatch):
    class OfferPageDriver:
        current_url = ""

        def get(self, url):
            self.current_url = url

    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr(
        "services.offer_claim._scan_and_click",
        lambda value: "https://evil.test/checkout",
    )
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(OfferPageDriver(), bridge=None)

    assert exc_info.value.code == "UNSAFE_CHECKOUT_URL"


def test_claim_trial_rejects_unsafe_checkout_redirect_from_real_scan(monkeypatch):
    class Cta:
        text = "Claim free trial"

        def __init__(self, driver):
            self.driver = driver

        def click(self):
            self.driver.current_url = "http://payments.google.com/checkout/x"

    class RedirectDriver:
        current_url = ""
        window_handles = ["main"]

        def __init__(self):
            self.cta = Cta(self)

        def get(self, url):
            self.current_url = url

        def find_elements(self, by, selector):
            if selector == "button":
                return [self.cta]
            return []

    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    with pytest.raises(AutomationError) as exc_info:
        claim_trial(RedirectDriver(), bridge=None)

    assert exc_info.value.code == "UNSAFE_CHECKOUT_URL"


def test_scan_continues_when_first_cta_leaves_offer_url_unchanged(monkeypatch):
    checkout_url = "https://payments.google.com/checkout/second"

    class Cta:
        text = "Claim free trial"

        def __init__(self, driver, redirect_url=None):
            self.driver = driver
            self.redirect_url = redirect_url

        def click(self):
            if self.redirect_url is not None:
                self.driver.current_url = self.redirect_url

    class TwoCtaDriver:
        current_url = ""
        window_handles = ["main"]

        def __init__(self):
            self.ctas = [Cta(self), Cta(self, checkout_url)]

        def get(self, url):
            self.current_url = url

        def find_elements(self, by, selector):
            if selector == "button":
                return self.ctas
            return []

    monkeypatch.setattr("services.offer_claim._warmup", lambda value: None)
    monkeypatch.setattr("services.offer_claim._dismiss_cookie_banner", lambda value: None)
    monkeypatch.setattr("services.offer_claim.time.sleep", lambda delay: None)

    assert claim_trial(TwoCtaDriver(), bridge=None) == checkout_url


def test_find_cta_candidates_by_keyword():
    class El:
        def __init__(self, text):
            self.text = text

    buttons = [El("Learn more"), El("Claim 12-month free trial of Gemini Pro"), El("Sign in")]
    cta = find_cta_candidates(buttons)
    assert len(cta) == 1 and "gemini" in cta[0].text.lower()


def test_find_cta_empty_text_skipped():
    class El:
        def __init__(self, text):
            self.text = text

    assert find_cta_candidates([El(""), El(None), El("redeem offer")]).pop().text == "redeem offer"


def test_find_cta_survives_broken_elements():
    class Broken:
        text = property(lambda self: (_ for _ in ()).throw(RuntimeError("stale")))

    assert find_cta_candidates([Broken()]) == []
