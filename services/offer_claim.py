"""Deteksi offer Gemini Pro di Google One → klik CTA → capture URL checkout."""
import logging
import random
import time

import config

log = logging.getLogger(__name__)


class ClaimError(Exception):
    pass


def is_checkout_url(url: str) -> bool:
    return any(pat in url for pat in config.CHECKOUT_URL_PATTERNS)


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
    """Jalankan flow claim. Return URL checkout. Raise ClaimError bila gagal."""
    _warmup(driver)
    driver.get(config.OFFERS_URL)
    time.sleep(random.uniform(3, 5))
    _dismiss_cookie_banner(driver)

    for attempt in range(2):  # dua pass scan (kadang CTA muncul setelah render lambat)
        url = _scan_and_click(driver)
        if url:
            return url
        if attempt == 0:
            driver.get(config.PLANS_URL)
            time.sleep(random.uniform(3, 5))

    _dump_debug(driver)
    raise ClaimError("Offer/CTA tidak ditemukan di one.google.com")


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
            if is_checkout_url(driver.current_url):
                return driver.current_url
            # cek link <a> href langsung
            links = driver.find_elements("css selector", "a[href]")
            for a in links:
                try:
                    href = a.get_attribute("href") or ""
                    if is_checkout_url(href):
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


def _dump_debug(driver) -> None:
    ts = int(time.time())
    try:
        driver.save_screenshot(str(config.LOGS_DIR / f"claim_fail_{ts}.png"))
        (config.LOGS_DIR / f"claim_fail_{ts}.html").write_text(
            driver.page_source, encoding="utf-8")
    except Exception:
        pass
