import pytest

from core.errors import AutomationError
from services.browser_waits import (
    click_first,
    normalize_selectors,
    wait_for_any,
    wait_for_transition,
)
from tests.fakes import FakeDriver


def test_normalize_selectors_flattens_groups_and_ignores_empty_values():
    assert normalize_selectors(["#first, #second", "", " #third "]) == [
        "#first",
        "#second",
        "#third",
    ]


def test_wait_for_any_tries_later_selector():
    driver = FakeDriver({"#missing": [], "input[name=day]": [object()]})

    found = wait_for_any(driver, "#missing, input[name=day]", timeout=0.1)

    assert found is driver.elements["input[name=day]"][0]


def test_wait_for_any_required_miss_has_structured_error():
    with pytest.raises(AutomationError) as exc_info:
        wait_for_any(FakeDriver({}), ["#a", "#b"], timeout=0.01)

    assert exc_info.value.code == "SELECTOR_NOT_FOUND"


def test_click_first_returns_false_when_optional_target_absent():
    driver = FakeDriver({})

    assert click_first(driver, ["#a", "#b"], timeout=0.01, required=False) is False


def test_click_first_uses_available_fallback():
    target = type("Target", (), {"click": lambda self: setattr(self, "clicked", True)})()
    driver = FakeDriver({"#fallback": [target]})

    assert click_first(driver, "#missing, #fallback", timeout=0.1) is True
    assert target.clicked is True


def test_wait_for_transition_accepts_a_new_url():
    driver = FakeDriver(url="https://accounts.google.com/start")
    driver.current_url = "https://myaccount.google.com/"

    assert wait_for_transition(
        driver,
        previous_url="https://accounts.google.com/start",
        markers=[],
        timeout=0.01,
    ) is True


def test_wait_for_transition_accepts_a_visible_marker():
    driver = FakeDriver({"main[role=main]": [object()]}, url="https://example.test/same")

    assert wait_for_transition(
        driver,
        previous_url=driver.current_url,
        markers=["main[role=main]"],
        timeout=0.01,
    ) is True


def test_wait_for_transition_returns_false_at_deadline():
    driver = FakeDriver(url="https://example.test/same")

    assert wait_for_transition(
        driver,
        previous_url=driver.current_url,
        markers=["#missing"],
        timeout=0.01,
    ) is False
