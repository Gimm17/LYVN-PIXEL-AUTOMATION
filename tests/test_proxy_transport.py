import json
import shutil
from pathlib import Path

import pytest

from core.errors import AutomationError
from core.proxy_manager import Proxy
from services.proxy_transport import capability_for, prepare_proxy_runtime


@pytest.mark.parametrize("proxy, mode", [
    (None, "direct"),
    (Proxy("1.2.3.4", 8080), "chrome-arg"),
    (Proxy("1.2.3.4", 8443, scheme="https"), "chrome-arg"),
    (Proxy("1.2.3.4", 1080, scheme="socks5"), "chrome-arg"),
    (Proxy("1.2.3.4", 8080, "user", "pass", "http"), "auth-extension"),
    (Proxy("1.2.3.4", 8443, "user", "pass", "https"), "auth-extension"),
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
    (Proxy("1.2.3.4", 8443, scheme="https"), "https://1.2.3.4:8443"),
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


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_authenticated_web_proxy_uses_extension_and_cleans_secrets(
        tmp_path, scheme):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", scheme)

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
    assert f'"scheme": "{scheme}"' in script
    assert "details.isProxy" in script
    assert "const MAX_AUTH_ATTEMPTS = 2;" in script
    assert "authAttempts.get(details.requestId)" in script
    assert "attempts >= MAX_AUTH_ATTEMPTS" in script
    assert "authAttempts.set(details.requestId, attempts + 1)" in script
    assert "callback({cancel: true})" in script

    extension_dir = runtime.extension_dir
    runtime.cleanup()

    assert not extension_dir.exists()


def test_cleanup_retries_transient_deletion_failure(monkeypatch, tmp_path):
    runtime = prepare_proxy_runtime(
        Proxy("proxy.example", 8080, "alice", "secret", "http"),
        tmp_path,
        "job-1",
    )
    extension_dir = runtime.extension_dir
    real_rmtree = shutil.rmtree
    attempts = []

    def flaky_rmtree(path, *, ignore_errors=False):
        attempts.append(path)
        if len(attempts) < 3:
            if ignore_errors:
                return
            raise PermissionError("temporary file lock")
        real_rmtree(path)

    monkeypatch.setattr("services.proxy_transport.shutil.rmtree", flaky_rmtree)

    runtime.cleanup()

    assert len(attempts) == 3
    assert not extension_dir.exists()


def test_cleanup_failure_is_bounded_and_sanitized(monkeypatch, tmp_path):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", "http")
    runtime = prepare_proxy_runtime(proxy, tmp_path, "job-1")
    extension_dir = runtime.extension_dir
    attempts = []

    def blocked_rmtree(path, *, ignore_errors=False):
        attempts.append(path)
        if ignore_errors:
            return
        raise PermissionError(f"{path}: alice secret")

    monkeypatch.setattr("services.proxy_transport.shutil.rmtree", blocked_rmtree)

    with pytest.raises(AutomationError) as exc_info:
        runtime.cleanup()

    assert len(attempts) == 3
    assert extension_dir.exists()
    assert exc_info.value.code == "PROXY_EXTENSION_CLEANUP_FAILED"
    assert str(extension_dir) not in exc_info.value.public_message
    assert proxy.username not in exc_info.value.public_message
    assert proxy.password not in exc_info.value.public_message


def test_construction_rollback_surfaces_cleanup_failure(monkeypatch, tmp_path):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", "http")
    attempts = []

    def fail_write(self, *args, **kwargs):
        raise OSError("alice secret write failed")

    def blocked_rmtree(path, *, ignore_errors=False):
        attempts.append(path)
        if ignore_errors:
            return
        raise PermissionError(f"{path}: alice secret")

    monkeypatch.setattr(Path, "write_text", fail_write)
    monkeypatch.setattr("services.proxy_transport.shutil.rmtree", blocked_rmtree)

    with pytest.raises(AutomationError) as exc_info:
        prepare_proxy_runtime(proxy, tmp_path, "job-1")

    assert len(attempts) == 3
    assert exc_info.value.code == "PROXY_EXTENSION_CLEANUP_FAILED"
    assert str(tmp_path) not in exc_info.value.public_message
    assert proxy.username not in exc_info.value.public_message
    assert proxy.password not in exc_info.value.public_message
    assert exc_info.value.__suppress_context__ is True
