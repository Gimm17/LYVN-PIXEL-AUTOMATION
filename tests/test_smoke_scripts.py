import threading
import time
from urllib.parse import urlparse

from core.job_manager import JobManager
from core.profile_paths import profile_path_for
from scripts import smoke_runtime, smoke_stealth


def test_runtime_smoke_is_local_and_prints_only_pass_lines(capsys):
    assert smoke_runtime.main() == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines
    assert all(line.startswith("PASS:") for line in lines)
    output = "\n".join(lines).lower()
    assert "smoke-secret-marker" not in output
    assert "fernet" not in output


def test_browser_smoke_uses_only_non_google_target_and_canonical_profile():
    assert urlparse(smoke_stealth.DIAGNOSTIC_URL).hostname == "bot.sannysoft.com"
    profile_name = profile_path_for(smoke_stealth.SMOKE_ACCOUNT_KEY).name
    assert profile_name.startswith("profile_")
    assert "browser-smoke" not in profile_name


def test_browser_smoke_timeout_keeps_resources_until_blocked_worker_ends(
    monkeypatch,
):
    builder_started = threading.Event()
    release_builder = threading.Event()
    lease_released = threading.Event()
    runtime_cleaned = threading.Event()
    driver_quit = threading.Event()
    outcome = []

    class FastJobManager(JobManager):
        def wait(self, job_id, timeout=None):
            shortened = min(timeout, 0.05) if timeout is not None else None
            return super().wait(job_id, shortened)

        def shutdown(self, timeout=10.0):
            shortened = min(timeout, 0.05) if timeout is not None else None
            return super().shutdown(shortened)

    class FakeProxyManager:
        def __init__(self, path):
            pass

        def reload(self):
            return 0

        def acquire(self, key):
            return None

    class FakeLease:
        def __init__(self, path):
            pass

        def acquire(self):
            assert not lease_released.is_set()

        def release(self):
            lease_released.set()

    class FakeRuntime:
        server_arg = None
        extension_dir = None

        def cleanup(self):
            runtime_cleaned.set()

    class FakeDriver:
        def set_page_load_timeout(self, timeout):
            pass

        def get(self, url):
            pass

        def execute_script(self, script):
            return "Adreno (TM) 750" if "37446" in script else None

        def save_screenshot(self, path):
            return True

        def quit(self):
            driver_quit.set()

    def blocked_build_driver(*args, **kwargs):
        builder_started.set()
        release_builder.wait()
        return FakeDriver()

    monkeypatch.setattr(smoke_stealth, "JobManager", FastJobManager)
    monkeypatch.setattr(smoke_stealth, "ProxyManager", FakeProxyManager)
    monkeypatch.setattr(smoke_stealth, "ProfileLease", FakeLease)
    monkeypatch.setattr(smoke_stealth, "detect_chrome_major", lambda: 151)
    monkeypatch.setattr(
        smoke_stealth,
        "prepare_proxy_runtime",
        lambda *args, **kwargs: FakeRuntime(),
    )
    monkeypatch.setattr(smoke_stealth, "make_options", lambda args: object())
    monkeypatch.setattr(smoke_stealth, "add_proxy_extension", lambda *args: None)
    monkeypatch.setattr(smoke_stealth, "build_driver", blocked_build_driver)

    runner = threading.Thread(target=lambda: outcome.append(smoke_stealth.main()))
    runner.start()
    try:
        assert builder_started.wait(1)
        time.sleep(0.2)
        assert runner.is_alive()
        assert not lease_released.is_set()
        assert not runtime_cleaned.is_set()
    finally:
        release_builder.set()
        runner.join(2)

    assert not runner.is_alive()
    assert outcome == [1]
    assert lease_released.is_set()
    assert runtime_cleaned.is_set()
    assert driver_quit.is_set()
