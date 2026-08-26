"""Deteksi offer Gemini Pro di Google One → klik CTA → capture URL checkout."""
import logging
import random
import time
from urllib.parse import urlparse

import config
from core.errors import AutomationError

log = logging.getLogger(__name__)

_CHECKOUT_PATHS = {
    "payments.google.com": ("/checkout",),
    "one.google.com": (
        "/checkout",
        "/redeem",
        "/enrollment",
        "/partner-eft-onboard",
    ),
    "store.google.com": ("/subscriptions",),
    "play.google.com": ("/store/account",),
}


def is_checkout_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        allowed_paths = _CHECKOUT_PATHS.get(parsed.hostname or "")
    except (TypeError, ValueError):
        return False
    if parsed.scheme != "https" or allowed_paths is None:
        return False
    return any(
        parsed.path == prefix or parsed.path.startswith(f"{prefix}/")
        for prefix in allowed_paths
    )


def should_retry(
    error: AutomationError,
    attempt: int,
    max_attempts: int,
) -> bool:
    return error.retryable and attempt + 1 < max_attempts


def retry_claim(
    operation,
    max_attempts: int,
    on_error,
    sleep_fn=time.sleep,
    delay_fn=lambda: random.uniform(*config.RETRY_DELAY_RANGE),
) -> str:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    for attempt in range(max_attempts):
        try:
            return operation()
        except AutomationError as error:
            on_error(error, attempt)
            if not should_retry(error, attempt, max_attempts):
                raise
            sleep_fn(delay_fn())
    raise RuntimeError("retry loop exited unexpectedly")


def find_cta_candidates(elements) -> list:
    """Filter elemen yang teksnya mengandung keyword offer."""
    out = []
    for el in elements:
        try:
            text = (el.text or "").strip().lower()
        except Exception:
            continue
        if not text:
            continue
        if any(kw in text for kw in config.OFFER_KEYWORDS):
            out.append(el)
    return out


def claim_trial(driver, bridge) -> str:
    """Jalankan flow claim dan hanya kembalikan URL checkout tepercaya."""
    _warmup(driver)
    _navigate_offer_page(driver, config.OFFERS_URL)
    time.sleep(random.uniform(3, 5))
    _dismiss_cookie_banner(driver)

    for attempt in range(2):  # dua pass scan (kadang CTA muncul setelah render lambat)
        url = _scan_and_click(driver)
        if url:
            if not is_checkout_url(url):
                raise AutomationError(
                    "UNSAFE_CHECKOUT_URL",
                    "URL checkout yang ditemukan tidak tepercaya.",
                )
            return url
        if not _is_known_offer_page(getattr(driver, "current_url", "")):
            raise AutomationError(
                "OFFER_PAGE_UNKNOWN",
                "Halaman penawaran Google tidak dapat dikenali.",
            )
        if attempt == 0:
            _navigate_offer_page(driver, config.PLANS_URL)
            time.sleep(random.uniform(3, 5))

    if not _is_known_offer_page(getattr(driver, "current_url", "")):
        raise AutomationError(
            "OFFER_PAGE_UNKNOWN",
            "Halaman penawaran Google tidak dapat dikenali.",
        )
    raise AutomationError(
        "OFFER_NOT_FOUND",
        "Offer/CTA tidak ditemukan di one.google.com.",
    )


def _navigate_offer_page(driver, url: str) -> None:
    try:
        driver.get(url)
    except AutomationError:
        raise
    except Exception as error:
        raise AutomationError(
            "OFFER_NAVIGATION_FAILED",
            "Halaman penawaran Google gagal dimuat.",
            retryable=True,
            penalize_proxy=True,
        ) from error


def _is_known_offer_page(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except (TypeError, ValueError):
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname == "one.google.com"
        and parsed.path in {"/offers", "/about/plans"}
    )


def _looks_like_checkout_candidate(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except (TypeError, ValueError):
        return False
    if parsed.hostname in _CHECKOUT_PATHS:
        return True
    return any(
        parsed.path == prefix or parsed.path.startswith(f"{prefix}/")
        for prefixes in _CHECKOUT_PATHS.values()
        for prefix in prefixes
    )


def _scan_and_click(driver) -> str | None:
    candidates = []
    for tag in ("button", "a"):
        try:
            candidates += find_cta_candidates(
                driver.find_elements("css selector", tag))
        except Exception:
            pass
    log.info("Kandidat CTA: %d", len(candidates))
    for el in candidates[:3]:
        try:
            before_handles = driver.window_handles
            el.click()
            time.sleep(random.uniform(4, 6))
            # pindah tab bila terbuka baru
            for h in driver.window_handles:
                if h not in before_handles:
                    driver.switch_to.window(h)
            if (
                is_checkout_url(driver.current_url)
                or _looks_like_checkout_candidate(driver.current_url)
            ):
                return driver.current_url
            # cek link <a> href langsung
            links = driver.find_elements("css selector", "a[href]")
            for a in links:
                try:
                    href = a.get_attribute("href") or ""
                    if is_checkout_url(href) or _looks_like_checkout_candidate(href):
                        return href
                except Exception:
                    continue
        except Exception as e:
            log.warning("klik CTA gagal: %s", e)
            continue
    return None


def _dismiss_cookie_banner(driver) -> None:
    # Selenium CSS tidak dukung :has-text (milik Playwright) — pakai bagian validnya
    for css in ("button span", 'button[id*="cookie"]', 'div[role="dialog"] button'):
        try:
            els = driver.find_elements("css selector", css)
        except Exception:
            continue
        for el in els[:4]:
            try:
                label = (el.text or "").lower()
                if any(w in label for w in ("accept", "terima", "setuju", "agree")):
                    el.click()
                    time.sleep(1)
                    return
            except Exception:
                continue


def _warmup(driver) -> None:
    """Kunjungan pemanasan singkat dengan scroll acak (pola autopixel)."""
    try:
        driver.get(config.WARMUP_URL)
        time.sleep(random.uniform(2, 4))
        driver.execute_script(
            "window.scrollBy(0, arguments[0]);",
            random.randint(300, 900))
        time.sleep(random.uniform(8, 15))
    except Exception as e:
        log.warning("warmup dilewati: %s", e)
