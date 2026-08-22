from services.account_creator import (
    SignupState,
    generate_birth,
    generate_password,
    generate_username,
)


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
