"""Small polling helpers for Selenium page transitions and selector fallbacks."""

import time
from collections.abc import Iterable

from core.errors import AutomationError


_POLL_INTERVAL = 0.05


def normalize_selectors(selectors: str | Iterable[str]) -> list[str]:
    """Return individual, non-empty CSS selectors in their configured order."""
    groups = [selectors] if isinstance(selectors, str) else selectors
    normalized: list[str] = []
    for group in groups:
        normalized.extend(
            selector.strip()
            for selector in group.split(",")
            if selector.strip()
        )
    return normalized


def _selector_not_found() -> AutomationError:
    return AutomationError(
        "SELECTOR_NOT_FOUND",
        "Elemen yang diperlukan tidak ditemukan pada halaman.",
    )


def wait_for_any(
    driver,
    selectors: str | Iterable[str],
    timeout: float,
    *,
    required: bool = True,
):
    """Poll every selector against one shared deadline and return the first match."""
    candidates = normalize_selectors(selectors)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        for selector in candidates:
            try:
                elements = driver.find_elements("css selector", selector)
            except Exception:
                continue
            if elements:
                return elements[0]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(_POLL_INTERVAL, remaining))

    if required:
        raise _selector_not_found()
    return None


def click_first(
    driver,
    selectors: str | Iterable[str],
    timeout: float = 10.0,
    *,
    required: bool = True,
) -> bool:
    """Click the first selector found, or return false for an optional miss."""
    element = wait_for_any(driver, selectors, timeout, required=required)
    if element is None:
        return False
    element.click()
    return True


def wait_for_transition(
    driver,
    previous_url: str,
    markers: str | Iterable[str],
    timeout: float,
    *,
    disappear_markers: str | Iterable[str] = (),
) -> bool:
    """Wait for navigation, a new marker, or prior markers to disappear."""
    candidates = normalize_selectors(markers)
    disappearing = normalize_selectors(disappear_markers)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        try:
            if driver.current_url != previous_url:
                return True
        except Exception:
            pass
        for selector in candidates:
            try:
                if driver.find_elements("css selector", selector):
                    return True
            except Exception:
                continue
        if disappearing:
            all_gone = True
            for selector in disappearing:
                try:
                    if driver.find_elements("css selector", selector):
                        all_gone = False
                        break
                except Exception:
                    all_gone = False
                    break
            if all_gone:
                return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(_POLL_INTERVAL, remaining))
