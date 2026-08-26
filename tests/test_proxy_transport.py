import json

import pytest

from core.errors import AutomationError
from core.proxy_manager import Proxy
from services.proxy_transport import capability_for, prepare_proxy_runtime


@pytest.mark.parametrize("proxy, mode", [
    (None, "direct"),
    (Proxy("1.2.3.4", 8080), "chrome-arg"),
    (Proxy("1.2.3.4", 1080, scheme="socks5"), "chrome-arg"),
    (Proxy("1.2.3.4", 8080, "user", "pass", "http"), "auth-extension"),
])
def test_supported_proxy_modes(proxy, mode):
    result = capability_for(proxy)

    assert result.supported is True
    assert result.mode == mode


def test_authenticated_socks5_is_rejected_explicitly():
    proxy = Proxy("1.2.3.4", 1080, "user", "pass", "socks5")

    result = capability_for(proxy)

    assert result.supported is False
    assert "SOCKS5" in result.reason


@pytest.mark.parametrize("proxy, expected_server_arg", [
    (None, None),
    (Proxy("1.2.3.4", 8080), "http://1.2.3.4:8080"),
    (Proxy("1.2.3.4", 1080, scheme="socks5"), "socks5://1.2.3.4:1080"),
])
def test_plain_proxy_runtime_uses_only_non_secret_server_arg(
        tmp_path, proxy, expected_server_arg):
    runtime = prepare_proxy_runtime(proxy, tmp_path, "job-1")

    assert runtime.server_arg == expected_server_arg
    assert runtime.extension_dir is None


def test_unsupported_authenticated_socks5_runtime_fails_before_launch(tmp_path):
    proxy = Proxy("1.2.3.4", 1080, "user", "pass", "socks5")

    with pytest.raises(AutomationError) as exc_info:
        prepare_proxy_runtime(proxy, tmp_path, "job-1")

    assert exc_info.value.code == "PROXY_AUTH_UNSUPPORTED"
    assert exc_info.value.retryable is False
    assert proxy.username not in exc_info.value.public_message
    assert proxy.password not in exc_info.value.public_message


def test_authenticated_http_proxy_uses_extension_and_cleans_secrets(tmp_path):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", "http")

    runtime = prepare_proxy_runtime(proxy, tmp_path, "job-1")

    assert runtime.server_arg is None
    assert runtime.extension_dir is not None
    manifest = json.loads(
        (runtime.extension_dir / "manifest.json").read_text(encoding="utf-8")
    )
    script = (runtime.extension_dir / "background.js").read_text(encoding="utf-8")
    assert manifest["manifest_version"] == 3
    assert set(manifest["permissions"]) == {
        "proxy", "storage", "webRequest", "webRequestAuthProvider",
    }
    assert manifest["background"]["service_worker"] == "background.js"
    assert "alice" in script and "secret" in script
    assert "details.isProxy" in script

    extension_dir = runtime.extension_dir
    runtime.cleanup()

    assert not extension_dir.exists()
