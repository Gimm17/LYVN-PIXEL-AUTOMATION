"""Persistent, page-driven Google signup workflow.

The workflow creates one local identity per account, stores it before browser
navigation, and reconciles every resume attempt against the page actually
shown by Google. Manual phone and OTP challenges remain operator-driven.
"""

from __future__ import annotations

import logging
import random
import re
import secrets
import string
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Protocol
from urllib.parse import urlsplit

import config
from core.errors import AutomationError
from services.browser_waits import click_first, wait_for_any, wait_for_transition

log = logging.getLogger(__name__)

_MAX_TRANSITIONS = 20
_SECRET_ASSIGNMENT_RE = re.compile(
    r"\b(password|passwd|token|secret|api[_-]?key)(\s*[=:]\s*)"
    r'(?:"[^"]*"|\'[^\']*\'|[^\s,;]+)',
    re.IGNORECASE,
)


class _AccountRepository(Protocol):
    def get(self, email: str) -> dict | None: ...

    def upsert(self, email: str, fields: dict) -> dict: ...


class SignupState(str, Enum):
    NAMES = "names"
    BIRTH_GENDER = "birth_gender"
    GMAIL_CHOICE = "gmail_choice"
    USERNAME_PICK = "username_pick"
    PASSWORD = "password"
    PHONE_CHALLENGE = "phone_challenge"
    OTP_CHALLENGE = "otp_challenge"
    RECOVERY_OPTIONAL = "recovery_optional"
    DONE = "done"
    FAILED = "failed"

    @classmethod
    def all_states(cls):
        return list(cls)


@dataclass
class SignupContext:
    first_name: str
    last_name: str
    birth_year: int
    birth_month: int
    birth_day: int
    username: str
    email: str
    password: str
    expected_state: str = SignupState.NAMES.value
    last_url: str = ""
    completed_states: list[str] = field(default_factory=list)
    attempt_count: int = 1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict) -> "SignupContext":
        values = dict(payload)
        values["completed_states"] = list(
            values.get("completed_states") or []
        )
        return cls(**values)


_STATE_MARKERS = {
    SignupState.NAMES: ("input[name=firstName]",),
    SignupState.BIRTH_GENDER: ("input[name=day]", "#day"),
    SignupState.GMAIL_CHOICE: (
        "gmail-choice",
        "#customOption",
        'div[role="radio"][data-value="custom"]',
    ),
    SignupState.USERNAME_PICK: ("input[name=Username]",),
    SignupState.PASSWORD: ("input[name=Passwd]",),
    SignupState.PHONE_CHALLENGE: (
        "input[type=tel]",
        "input[name=phoneNumber]",
    ),
    SignupState.OTP_CHALLENGE: ("input[name=code]", "#code"),
    SignupState.RECOVERY_OPTIONAL: ("recovery-optional",),
    SignupState.DONE: (
        "account-marker",
        'a[href*="SignOutOptions"]',
        'a[aria-label*="Google Account"]',
        'button[aria-label*="Google Account"]',
    ),
}

_FIELD_SELECTORS = {
    "first_name": ("input[name=firstName]", config.SIGNUP_SELECTORS["first_name"]),
    "last_name": ("input[name=lastName]", config.SIGNUP_SELECTORS["last_name"]),
    "birth_day": ("input[name=day]", config.SIGNUP_SELECTORS["day"]),
    "birth_month": ("select[name=month]", config.SIGNUP_SELECTORS["month"]),
    "birth_year": ("input[name=year]", config.SIGNUP_SELECTORS["year"]),
    "gender": ("select[name=gender]", config.SIGNUP_SELECTORS["gender"]),
    "username": ("input[name=Username]", config.SIGNUP_SELECTORS["username_input"]),
    "password": ("input[name=Passwd]", config.SIGNUP_SELECTORS["password_input"]),
    "password_confirm": (
        "input[name=PasswdAgain]",
        config.SIGNUP_SELECTORS["password_confirm"],
    ),
    "phone": (
        "input[type=tel]",
        "input[name=phoneNumber]",
        config.SIGNUP_SELECTORS["phone_input"],
    ),
    "otp": ("input[name=code]", "#code", config.SIGNUP_SELECTORS["otp_input"]),
}

_FIRST_NAMES = ["Budi", "Siti", "Andi", "Rina", "Dewi", "Agus"]
_LAST_NAMES = ["Santoso", "Wijaya", "Putri", "Pratama", "Lestari"]


def classify_signup_page(driver) -> SignupState | None:
    """Return the state represented by the first visible stable marker."""
    for state, markers in _STATE_MARKERS.items():
        if _has_visible_marker(driver, markers):
            return state
    return None


def _has_visible_marker(driver, markers) -> bool:
    for marker in markers:
        try:
            elements = driver.find_elements("css selector", marker)
            if any(_element_is_visible(element) for element in elements):
                return True
        except Exception:
            continue
    return False


def _element_is_visible(element) -> bool:
    is_displayed = getattr(element, "is_displayed", None)
    if not callable(is_displayed):
        return True
    try:
        return bool(is_displayed())
    except Exception:
        return False


def generate_username(first: str, last: str) -> str:
    base = f"{first}.{last}".lower().replace(" ", "")
    suffix = random.randint(10, 9999)
    return f"{base}{suffix}"[:30]


def generate_password(length: int = 16) -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(char.isdigit() for char in password)
            and any(char.isupper() for char in password)
            and any(char.islower() for char in password)
        ):
            return password


def generate_birth() -> tuple[int, int, int]:
    return (
        random.randint(1985, 2003),
        random.randint(1, 12),
        random.randint(1, 28),
    )


def _is_authenticated_completion(driver) -> bool:
    try:
        parsed = urlsplit(str(driver.current_url))
    except Exception:
        return False
    if (
        parsed.hostname == "accounts.google.com"
        and "signup" in parsed.path.casefold()
    ):
        return False
    return _has_visible_marker(driver, _STATE_MARKERS[SignupState.DONE])


def _sanitize_message(message: str) -> str:
    cleaned = " ".join(str(message).split())
    cleaned = _SECRET_ASSIGNMENT_RE.sub(r"\1\2[REDACTED]", cleaned)
    return cleaned[:500] or "Signup failed."


class AccountCreator:
    def __init__(self, driver, store: _AccountRepository, bridge):
        self.driver = driver
        self.store = store
        self.bridge = bridge

    def start(self) -> dict:
        """Create and persist one identity before opening Google."""
        return self._start_with_username()

    def run(self, email_hint: str | None = None) -> dict:
        """Compatibility entrypoint backed by the persistent state machine."""
        if email_hint:
            hinted_email = _email_for_hint(email_hint)
            existing = self.store.get(hinted_email)
            if (
                existing
                and existing.get("status") == "incomplete"
                and isinstance(existing.get("signup_context"), dict)
            ):
                return self.resume(hinted_email)
            return self._start_with_username(hinted_email.split("@", 1)[0])
        return self.start()

    def _start_with_username(self, username_hint: str | None = None) -> dict:
        first_name = random.choice(_FIRST_NAMES)
        last_name = random.choice(_LAST_NAMES)
        birth_year, birth_month, birth_day = generate_birth()
        username = username_hint or generate_username(first_name, last_name)
        context = SignupContext(
            first_name=first_name,
            last_name=last_name,
            birth_year=birth_year,
            birth_month=birth_month,
            birth_day=birth_day,
            username=username,
            email=f"{username}@gmail.com",
            password=generate_password(),
        )
        self._persist_context(context, status="incomplete")
        try:
            self.driver.get(config.SIGNUP_URL)
            context.last_url = self.driver.current_url
            self._persist_context(context, status="incomplete")
            return self._run_page_driven(context)
        except AutomationError as error:
            self._persist_failure(context, error)
            raise

    def resume(self, email: str) -> dict:
        """Continue an incomplete signup without regenerating its identity."""
        record = self.store.get(email)
        if not record or record.get("status") != "incomplete":
            raise AutomationError(
                "SIGNUP_CONTEXT_MISSING",
                "No incomplete signup context exists for this account.",
            )
        payload = record.get("signup_context")
        if not isinstance(payload, dict):
            raise AutomationError(
                "SIGNUP_CONTEXT_MISSING",
                "No incomplete signup context exists for this account.",
            )
        try:
            context = SignupContext.from_dict(payload)
        except (TypeError, ValueError) as error:
            raise AutomationError(
                "SIGNUP_CONTEXT_INVALID",
                "The saved signup context is invalid.",
            ) from error
        context.attempt_count += 1
        self._persist_context(context, status="incomplete")
        try:
            return self._run_page_driven(context)
        except AutomationError as error:
            self._persist_failure(context, error)
            raise

    def _persist_context(self, context: SignupContext, **fields) -> None:
        self.store.upsert(
            context.email,
            {"signup_context": context.to_dict(), **fields},
        )

    def _persist_failure(
        self, context: SignupContext, error: AutomationError
    ) -> None:
        try:
            context.last_url = self.driver.current_url
        except Exception:
            pass
        actual_state = classify_signup_page(self.driver)
        if actual_state is not None:
            context.expected_state = actual_state.value
        self._persist_context(
            context,
            status="incomplete",
            signup_state=context.expected_state,
            last_error_code=error.code,
            last_error_message=_sanitize_message(error.public_message),
            last_error_at=datetime.now(timezone.utc).isoformat(),
        )

    def _run_page_driven(self, context: SignupContext) -> dict:
        for _ in range(_MAX_TRANSITIONS):
            self._check_cancelled()
            state = classify_signup_page(self.driver)
            if state == SignupState.DONE:
                if not _is_authenticated_completion(self.driver):
                    raise AutomationError(
                        "SIGNUP_SUCCESS_UNVERIFIED",
                        "Google account creation could not be verified.",
                    )
                self._persist_context(
                    context,
                    status="created",
                    password=context.password,
                    signup_state=SignupState.DONE.value,
                )
                return {
                    "email": context.email,
                    "state": SignupState.DONE.value,
                    "status": "created",
                }
            if state is None:
                if SignupState.RECOVERY_OPTIONAL.value in context.completed_states:
                    raise AutomationError(
                        "SIGNUP_SUCCESS_UNVERIFIED",
                        "Google account creation could not be verified.",
                    )
                raise AutomationError(
                    "SIGNUP_STATE_UNKNOWN",
                    "The current signup page could not be identified.",
                )

            previous_url = self.driver.current_url
            already_advanced = self._handle_state(state, context)
            if not already_advanced:
                self._advance_page()
            next_state = self._wait_for_state_transition(previous_url, state)
            if self.driver.current_url == previous_url and next_state == state:
                raise AutomationError(
                    "SIGNUP_STATE_STALLED",
                    "The signup page did not advance.",
                )
            if state.value not in context.completed_states:
                context.completed_states.append(state.value)
            context.expected_state = (
                next_state.value if next_state is not None else state.value
            )
            context.last_url = self.driver.current_url
            self._persist_context(context, status="incomplete")

        raise AutomationError(
            "SIGNUP_TRANSITION_LIMIT",
            "The signup flow exceeded its transition limit.",
        )

    def _check_cancelled(self) -> None:
        check = getattr(self.bridge, "raise_if_cancelled", None)
        if callable(check):
            check()

    def _handle_state(
        self, state: SignupState, context: SignupContext
    ) -> bool:
        if state == SignupState.NAMES:
            self._type_field("first_name", context.first_name)
            self._type_field("last_name", context.last_name)
        elif state == SignupState.BIRTH_GENDER:
            self._type_field("birth_day", str(context.birth_day))
            self._type_field("birth_month", str(context.birth_month))
            self._type_field("birth_year", str(context.birth_year))
            self._type_field("gender", "1")
        elif state == SignupState.GMAIL_CHOICE:
            return self._click_if_it_transitions(
                config.SIGNUP_SELECTORS["gmail_radio_create"]
            )
        elif state == SignupState.USERNAME_PICK:
            self._type_field("username", context.username)
        elif state == SignupState.PASSWORD:
            self._type_field("password", context.password)
            self._type_field("password_confirm", context.password, required=False)
        elif state == SignupState.PHONE_CHALLENGE:
            answer = self._challenge_answer(
                "Google requires a phone number for verification.", "phone"
            )
            self._type_field("phone", answer)
        elif state == SignupState.OTP_CHALLENGE:
            answer = self._challenge_answer(
                "Enter the verification code sent by Google.", "otp"
            )
            self._type_field("otp", answer)
        elif state == SignupState.RECOVERY_OPTIONAL:
            return self._click_if_it_transitions(
                (
                    config.SIGNUP_SELECTORS["skip_button"],
                    config.SIGNUP_SELECTORS["yes_enroll"],
                )
            )
        else:
            raise AutomationError(
                "SIGNUP_STATE_UNKNOWN",
                "The current signup page could not be handled.",
            )
        return False

    def _challenge_answer(self, prompt: str, kind: str) -> str:
        request = self.bridge.request(prompt, kind=kind)
        if request.cancelled:
            raise AutomationError("JOB_CANCELLED", "Job cancelled.")
        if request.timed_out or not request.answer:
            raise AutomationError(
                "CHALLENGE_TIMEOUT",
                "The verification challenge timed out.",
            )
        return str(request.answer)

    def _type_field(
        self, logical_name: str, value: str, *, required: bool = True
    ) -> bool:
        element = wait_for_any(
            self.driver,
            _FIELD_SELECTORS[logical_name],
            timeout=0,
            required=required,
        )
        if element is None:
            return False
        element.clear()
        element.send_keys(value)
        return True

    def _click_if_it_transitions(self, selectors) -> bool:
        previous_url = self.driver.current_url
        previous_state = classify_signup_page(self.driver)
        clicked = click_first(
            self.driver,
            selectors,
            timeout=0,
            required=False,
        )
        return bool(
            clicked
            and (
                self.driver.current_url != previous_url
                or classify_signup_page(self.driver) != previous_state
            )
        )

    def _advance_page(self) -> None:
        advance = getattr(self.driver, "advance", None)
        if callable(advance):
            advance()
            return
        click_first(
            self.driver,
            config.SIGNUP_SELECTORS["next_button"],
            timeout=10,
        )

    def _wait_for_state_transition(
        self, previous_url: str, previous_state: SignupState
    ) -> SignupState | None:
        next_markers = [
            marker
            for state, markers in _STATE_MARKERS.items()
            if state != previous_state
            for marker in markers
        ]
        wait_for_transition(
            self.driver,
            previous_url,
            next_markers,
            timeout=getattr(self.driver, "transition_timeout", 10),
            disappear_markers=_STATE_MARKERS[previous_state],
        )
        return classify_signup_page(self.driver)


def _email_for_hint(email_hint: str) -> str:
    value = str(email_hint).strip()
    local_part = value.split("@", 1)[0]
    return f"{local_part}@gmail.com"
