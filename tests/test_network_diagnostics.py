import pytest
import requests

from core.errors import AutomationError
from services.network_diagnostics import classify_geo, probe_ip


class StubResponse:
    def __init__(self, payload=None, *, http_error=None, json_error=None):
        self._payload = payload
        self._http_error = http_error
        self._json_error = json_error

    def raise_for_status(self):
        if self._http_error is not None:
            raise self._http_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


def test_geo_indonesia_ok():
    assert classify_geo({"success": True, "country": "ID",
                         "connection": {"isp": "Telkomsel"}}) == "ok"


def test_geo_datacenter_flagged():
    result = classify_geo({"success": True, "country": "US",
                           "connection": {"isp": "Amazon Technologies"}})
    assert result == "datacenter"


def test_geo_error_when_unsuccessful():
    assert classify_geo({"success": False}) == "error"


def test_geo_missing_connection_is_ok():
    assert classify_geo({"success": True, "country": "SG"}) == "ok"


def test_probe_ip_returns_successful_sanitized_payload(monkeypatch):
    payload = {
        "success": True,
        "ip": "203.0.113.4",
        "country_code": "ID",
        "connection": {"isp": "Telkomsel"},
    }
    monkeypatch.setattr(
        "services.network_diagnostics.requests.get",
        lambda *args, **kwargs: StubResponse(payload),
    )

    assert probe_ip("http://alice:secret@proxy.example:8080") == payload


@pytest.mark.parametrize("failure", [
    requests.Timeout("alice:secret timed out"),
    requests.ConnectionError("alice:secret connection failed"),
])
def test_probe_ip_sanitizes_request_failures(monkeypatch, failure):
    def fail_request(*args, **kwargs):
        raise failure

    monkeypatch.setattr(
        "services.network_diagnostics.requests.get",
        fail_request,
    )

    with pytest.raises(AutomationError) as exc_info:
        probe_ip("http://alice:secret@proxy.example:8080")

    error = exc_info.value
    assert error.code == "PROXY_NETWORK_FAILURE"
    assert error.retryable is True
    assert error.penalize_proxy is True
    assert "alice" not in error.public_message
    assert "secret" not in error.public_message


@pytest.mark.parametrize("response", [
    StubResponse(http_error=requests.HTTPError("alice:secret bad gateway")),
    StubResponse(json_error=ValueError("alice:secret invalid JSON")),
    StubResponse({"success": False, "message": "alice:secret rejected"}),
])
def test_probe_ip_sanitizes_unsuccessful_responses(monkeypatch, response):
    monkeypatch.setattr(
        "services.network_diagnostics.requests.get",
        lambda *args, **kwargs: response,
    )

    with pytest.raises(AutomationError) as exc_info:
        probe_ip("http://alice:secret@proxy.example:8080")

    error = exc_info.value
    assert error.code == "PROXY_NETWORK_FAILURE"
    assert error.retryable is True
    assert error.penalize_proxy is True
    assert "alice" not in error.public_message
    assert "secret" not in error.public_message
