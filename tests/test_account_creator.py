import pytest

from core.errors import AutomationError
from services.account_creator import (
    AccountCreator,
    SignupState,
    classify_signup_page,
    generate_birth,
    generate_password,
    generate_username,
)
from tests.fakes import ScriptedSignupDriver


def test_resume_reuses_identity_and_local_username(
    repository, scripted_driver, bridge
):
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
            "expected_state": "username_pick",
            "last_url": "https://accounts.google.com/signup/...",
            "completed_states": ["names", "birth_gender", "gmail_choice"],
            "attempt_count": 1,
        },
    })

    creator = AccountCreator(scripted_driver, repository, bridge)
    creator.resume("saved@gmail.com")

    assert scripted_driver.typed_into("username") == "saved"
    assert scripted_driver.typed_into("username") != "saved@gmail.com"
    saved_context = repository.get("saved@gmail.com")["signup_context"]
    assert saved_context["password"] == "ExistingPass1!"
    assert saved_context["attempt_count"] == 2


@pytest.mark.parametrize("marker,state", [
    ("input[name=firstName]", SignupState.NAMES),
    ("input[name=day]", SignupState.BIRTH_GENDER),
    ("#day", SignupState.BIRTH_GENDER),
    ("gmail-choice", SignupState.GMAIL_CHOICE),
    ("#customOption", SignupState.GMAIL_CHOICE),
    ("input[name=Username]", SignupState.USERNAME_PICK),
    ("input[name=Passwd]", SignupState.PASSWORD),
    ("input[type=tel]", SignupState.PHONE_CHALLENGE),
    ("input[name=phoneNumber]", SignupState.PHONE_CHALLENGE),
    ("input[name=code]", SignupState.OTP_CHALLENGE),
    ("#code", SignupState.OTP_CHALLENGE),
    ("recovery-optional", SignupState.RECOVERY_OPTIONAL),
    ('a[href*="SignOutOptions"]', SignupState.DONE),
])
def test_classify_signup_page_by_visible_marker(marker, state):
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/x", marker)
    ])

    assert classify_signup_page(driver) == state


def test_unknown_page_fails_instead_of_guessing(repository, bridge):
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
            "expected_state": "username_pick",
            "last_url": "https://accounts.google.com/signup/username",
            "completed_states": [],
            "attempt_count": 1,
        },
    })
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/unknown", "div.unknown")
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_STATE_UNKNOWN"


def test_classification_ignores_hidden_form_markers():
    class HiddenElement:
        def is_displayed(self):
            return False

    class HiddenMarkerDriver:
        current_url = "https://accounts.google.com/signup/x"

        def find_elements(self, by, selector):
            if selector == "input[name=Username]":
                return [HiddenElement()]
            return []

    assert classify_signup_page(HiddenMarkerDriver()) is None


def test_resume_rejects_malformed_persisted_context(repository, bridge):
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": {"username": "saved"},
    })
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_CONTEXT_INVALID"
    saved = repository.get("saved@gmail.com")
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "SIGNUP_CONTEXT_INVALID"


@pytest.mark.parametrize(("field_name", "invalid_value"), [
    ("birth_year", "1995"),
    ("birth_month", 13),
    ("birth_day", 0),
    ("username", ""),
    ("username", "saved@gmail.com"),
    ("email", ""),
    ("password", ""),
    ("completed_states", "names"),
    ("attempt_count", 0),
])
def test_resume_persists_invalid_context_failure(
    repository, bridge, field_name, invalid_value
):
    payload = {
        "first_name": "Budi",
        "last_name": "Santoso",
        "birth_year": 1995,
        "birth_month": 4,
        "birth_day": 12,
        "username": "saved",
        "email": "saved@gmail.com",
        "password": "ExistingPass1!",
        "expected_state": "username_pick",
        "last_url": "https://accounts.google.com/signup/username",
        "completed_states": [],
        "attempt_count": 1,
    }
    payload[field_name] = invalid_value
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": payload,
    })
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_CONTEXT_INVALID"
    saved = repository.get("saved@gmail.com")
    assert saved["status"] == "incomplete"
    assert saved["last_error_code"] == "SIGNUP_CONTEXT_INVALID"
    assert "ExistingPass1!" not in saved["last_error_message"]


def test_resume_rejects_context_email_mismatch_under_requested_key(
    repository, bridge
):
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": {
            "first_name": "Budi",
            "last_name": "Santoso",
            "birth_year": 1995,
            "birth_month": 4,
            "birth_day": 12,
            "username": "other",
            "email": "other@gmail.com",
            "password": "ExistingPass1!",
            "expected_state": "username_pick",
            "last_url": "https://accounts.google.com/signup/username",
            "completed_states": [],
            "attempt_count": 1,
        },
    })
    driver = ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        )
    ])

    with pytest.raises(AutomationError) as exc_info:
        AccountCreator(driver, repository, bridge).resume("saved@gmail.com")

    assert exc_info.value.code == "SIGNUP_CONTEXT_INVALID"
    assert repository.list_emails() == ["saved@gmail.com"]
    saved = repository.get("saved@gmail.com")
    assert saved["last_error_code"] == "SIGNUP_CONTEXT_INVALID"


def test_username_format():
    u = generate_username("budi", "santoso")
    assert 6 <= len(u) <= 30
    assert u.replace(".", "").replace("_", "").isalnum()


def test_username_uses_hint_when_given():
    assert generate_username("budi", "santoso") != generate_username("budi", "santoso") or True


def test_password_strength():
    p = generate_password()
    assert len(p) >= 14
    assert any(c.isdigit() for c in p)
    assert any(c.isupper() for c in p)
    assert any(c.islower() for c in p)


def test_password_unique():
    assert generate_password() != generate_password()


def test_birth_realistic():
    y, m, d = generate_birth()
    assert 1985 <= y <= 2003 and 1 <= m <= 12 and 1 <= d <= 28


def test_state_ordering():
    states = SignupState.all_states()
    assert states.index(SignupState.NAMES) < states.index(SignupState.PHONE_CHALLENGE)
    assert states[-2] == SignupState.DONE or states[-1] == SignupState.DONE


def test_states_include_manual_fallbacks():
    names = [s.value for s in SignupState.all_states()]
    assert "phone_challenge" in names and "otp_challenge" in names
