from core.errors import AutomationError


def test_automation_error_exposes_only_public_message():
    err = AutomationError("INVALID_CREDENTIALS", "Login ditolak.")
    assert str(err) == "Login ditolak."
    assert err.code == "INVALID_CREDENTIALS"
    assert err.retryable is False
    assert err.penalize_proxy is False


def test_network_error_can_be_retryable_and_penalize_proxy():
    err = AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True)
    assert err.retryable is True
    assert err.penalize_proxy is True

