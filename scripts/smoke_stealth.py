"""Visible, non-Google Chrome smoke check for the configured browser runtime."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).parent.parent))

import config
from core.job_manager import JobManager, JobStatus
from core.profile_paths import ProfileLease, profile_path_for
from core.proxy_manager import ProxyManager
from services.browser_factory import (
    add_proxy_extension,
    build_chrome_args,
    build_driver,
    detect_chrome_major,
    make_options,
)
from services.device_simulator import create_device_profile
from services.proxy_transport import capability_for, prepare_proxy_runtime


DIAGNOSTIC_URL = "https://bot.sannysoft.com/"
SMOKE_ACCOUNT_KEY = "browser-smoke@lyvn.invalid"


def main() -> int:
    chrome_major = detect_chrome_major()
    if chrome_major is None:
        print("FAIL: Chrome installation/version was not detected")
        return 1

    proxy_manager = ProxyManager(config.PROXIES_FILE)
    proxy_manager.reload()
    proxy = proxy_manager.acquire("browser-smoke")
    capability = capability_for(proxy)
    if not capability.supported:
        print(f"FAIL: proxy capability unsupported ({capability.reason})")
        return 1

    manager = JobManager(max_workers=1)
    state: dict[str, object] = {}
    profile_dir = profile_path_for(SMOKE_ACCOUNT_KEY)
    lease = ProfileLease(profile_dir)

    def browser_worker(context) -> None:
        runtime = None
        driver = None
        driver_registered = False
        lease_acquired = False
        temp_directory = TemporaryDirectory(prefix="lyvn-browser-smoke-")
        try:
            lease.acquire()
            lease_acquired = True
            runtime = prepare_proxy_runtime(
                proxy,
                Path(temp_directory.name),
                context.job_id,
            )
            profile = create_device_profile(chrome_major=chrome_major)
            args = build_chrome_args(
                str(profile_dir),
                runtime.server_arg,
                headless=False,
            )
            options = make_options(args)
            add_proxy_extension(options, runtime)
            driver = build_driver(
                options,
                profile,
                chrome_major=chrome_major,
            )
            context.register_driver(driver)
            driver_registered = True
            # Cancellation can arrive while uc.Chrome is still constructing.
            # Do not touch the browser after late registration closes it.
            context.raise_if_cancelled()
            driver.set_page_load_timeout(30)
            driver.get(DIAGNOSTIC_URL)
            time.sleep(5)
            webdriver_value = driver.execute_script(
                "return navigator.webdriver"
            )
            gpu = driver.execute_script(
                "const c = document.createElement('canvas');"
                "const gl = c.getContext('webgl');"
                "return gl ? gl.getParameter(37446) : 'no-webgl';"
            )
            screenshot = config.LOGS_DIR / "smoke_stealth.png"
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            saved = driver.save_screenshot(str(screenshot))
            if webdriver_value not in (None, False, "undefined"):
                raise RuntimeError("navigator.webdriver was exposed")
            if "Adreno" not in str(gpu):
                raise RuntimeError("expected WebGL renderer was not active")
            if not saved:
                raise RuntimeError("diagnostic screenshot was not written")
            state["screenshot"] = screenshot
        except BaseException as error:
            state["error_type"] = type(error).__name__
            raise
        finally:
            try:
                if driver is not None:
                    try:
                        driver.quit()
                    finally:
                        if driver_registered:
                            context.unregister_driver(driver)
            finally:
                try:
                    if runtime is not None:
                        runtime.cleanup()
                finally:
                    try:
                        if lease_acquired:
                            lease.release()
                    finally:
                        temp_directory.cleanup()

    try:
        job = manager.submit(
            "browser-smoke",
            chat_id=0,
            user_id=0,
            account=SMOKE_ACCOUNT_KEY,
            worker=browser_worker,
        )
        timed_out = False
        try:
            result = manager.wait(job.job_id, timeout=45)
        except TimeoutError:
            timed_out = True
            manager.request_cancel(job.job_id, chat_id=0, user_id=0)
            # Python cannot safely kill a thread blocked inside driver creation.
            # Wait for its finally block so proxy/profile resources remain owned.
            result = manager.wait(job.job_id, timeout=None)

        if timed_out:
            print("FAIL: browser diagnostic timed out after 45 seconds")
            return 1

        if result.status != JobStatus.SUCCEEDED:
            error_type = state.get("error_type", result.error_code or "unknown")
            print(f"FAIL: browser diagnostic failed ({error_type})")
            return 1

        print(f"PASS: detected Chrome major {chrome_major}")
        print(f"PASS: proxy capability {capability.mode}")
        print(f"PASS: non-Google diagnostic {DIAGNOSTIC_URL}")
        print(f"PASS: screenshot {state['screenshot']}")
        print("PASS: managed Chrome cleanup")
        return 0
    finally:
        manager.shutdown(timeout=None)


if __name__ == "__main__":
    raise SystemExit(main())
