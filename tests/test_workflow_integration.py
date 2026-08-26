"""Integration coverage for persisted account-creation workflows."""

import pytest

from core.errors import AutomationError
from services.account_creator import AccountCreator
from tests.fakes import FakeBridge, ScriptedSignupDriver


def _seed_incomplete(repository, *, expected_state="names"):
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": {
            "first_name": "Budi",
            "last_name": "Santoso",
            "birth_year": 1995,
            "birth_month": 4,
            "birth_day": 12,
            "username": "saved",
            "email": "saved@gmail.com",
            "password": "ExistingPass1!",
            "expected_state": expected_state,
            "last_url": "https://accounts.google.com/signup/previous",
            "completed_states": [],
            "attempt_count": 1,
        },
    })


def test_start_persists_identity_before_google_navigation(repository, bridge):
    observed = {}

    class InspectingDriver(ScriptedSignupDriver):
        def get(self, url):
            emails = repository.list_emails()
            assert len(emails) == 1
            record = repository.get(emails[0])
            observed["email"] = emails[0]
            observed["context"] = record["signup_context"].copy()
            observed["status"] = record["status"]
            self.current_url = url

    driver = InspectingDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).start()

    assert observed["status"] == "incomplete"
    assert observed["context"]["attempt_count"] == 1
    assert observed["context"]["email"] == observed["email"]
    assert observed["context"]["username"] + "@gmail.com" == observed["email"]
    assert result["email"] == observed["email"]


def test_marker_change_on_same_url_counts_as_transition(repository, bridge):
    _seed_incomplete(repository, expected_state="username_pick")
    signup_url = "https://accounts.google.com/signup/form"
    driver = ScriptedSignupDriver([
        (signup_url, "input[name=Username]"),
        (signup_url, "input[name=Passwd]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.typed_into("username") == "saved"
    assert driver.typed_into("password") == "ExistingPass1!"


def test_resume_executes_handlers_for_actual_scripted_pages(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/names", "input[name=firstName]"),
        ("https://accounts.google.com/signup/birth", "input[name=day]"),
        ("https://accounts.google.com/signup/phone", "input[type=tel]"),
        ("https://accounts.google.com/signup/otp", "input[name=code]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert result["status"] == "created"
    assert driver.typed_into("first_name") == "Budi"
    assert driver.typed_into("last_name") == "Santoso"
    assert driver.typed_into("birth_day") == "12"
    assert driver.typed_into("birth_month") == "4"
    assert driver.typed_into("birth_year") == "1995"
    assert driver.typed_into("phone") == "123456"
    assert driver.typed_into("otp") == "123456"
    assert [request[1] for request in bridge.requests] == ["phone", "otp"]


def test_resume_checks_job_cancellation_before_handling_page(repository):
    _seed_incomplete(repository, expected_state="username_pick")

    class CancelledBridge(FakeBridge):
        def raise_if_cancelled(self):
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")

    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, CancelledBridge()).resume(
            "saved@gmail.com"
        )

    assert exc_info.value.code == "JOB_CANCELLED"
    assert driver.typed_into("username") is None


def test_exhausted_handlers_without_authenticated_signal_is_not_success(
    repository, bridge
):
    _seed_incomplete(repository, expected_state="recovery_optional")
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/recovery",
            "recovery-optional",
        ),
        (
            "https://accounts.google.com/signup/complete",
            "div.unknown",
        ),
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_account_marker_inside_signup_is_not_authenticated(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/complete", "account-marker")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"


def test_automation_failure_is_persisted_with_sanitized_message(repository):
    _seed_incomplete(repository, expected_state="username_pick")

    class FailingBridge(FakeBridge):
        def raise_if_cancelled(self):
            raise AutomationError(
                "UPSTREAM_FAILURE",
                "password=ExistingPass1! was rejected",
            )

    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError):
        AccountCreator(driver, repository, FailingBridge()).resume(
            "saved@gmail.com"
        )

    saved = repository.get("saved@gmail.com")
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "UPSTREAM_FAILURE"
    assert saved["last_error_message"] == "password=[REDACTED] was rejected"
    assert saved["last_error_at"].endswith("+00:00")
    assert saved["signup_context"]["last_url"] == driver.current_url


def test_start_persists_structured_navigation_failure(repository, bridge):
    class NavigationFailureDriver(ScriptedSignupDriver):
        def get(self, url):
            raise AutomationError(
                "SIGNUP_NAVIGATION_FAILED",
                "Signup navigation failed.",
            )

    driver = NavigationFailureDriver([
        ("about:blank", "div.unknown")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).start()

    assert exc_info.value.code == "SIGNUP_NAVIGATION_FAILED"
    emails = repository.list_emails()
    assert len(emails) == 1
    saved = repository.get(emails[0])
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "SIGNUP_NAVIGATION_FAILED"


def test_real_authenticated_marker_outside_signup_completes(repository, bridge):
    _seed_incomplete(repository)
    driver = ScriptedSignupDriver([
        (
            "https://myaccount.google.com/",
            'a[href*="SignOutOptions"]',
        )
    ])

    result = AccountCreator(driver, repository, bridge).resume(
        "saved@gmail.com"
    )

    assert result["status"] == "created"
    assert repository.get("saved@gmail.com")["status"] == "created"


def test_legacy_run_entrypoint_routes_incomplete_email_to_real_resume(
    repository, bridge
):
    _seed_incomplete(repository, expected_state="username_pick")

    class ResumeDriver(ScriptedSignupDriver):
        def get(self, url):
            raise AssertionError("resume must reconcile the current page")

    driver = ResumeDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).run(
        email_hint="saved@gmail.com"
    )

    assert result["status"] == "created"
    assert driver.typed_into("username") == "saved"
    assert driver.typed_into("password") == "ExistingPass1!"


def test_legacy_run_entrypoint_persists_local_part_for_new_hint(
    repository, bridge
):
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])

    result = AccountCreator(driver, repository, bridge).run(
        email_hint="saved@gmail.com"
    )

    assert result["email"] == "saved@gmail.com"
    assert driver.typed_into("username") == "saved"
    saved_context = repository.get("saved@gmail.com")["signup_context"]
    assert saved_context["username"] == "saved"
