"""Factory undetected-chromedriver dengan CDP mobile emulation Pixel 10 Pro."""
import os
import re
import shutil
import subprocess

import undetected_chromedriver as uc

from services.device_simulator import DeviceProfile, create_device_profile
from services.proxy_transport import ProxyRuntime

BASE_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--window-size=400,900",
]

_CHROME_PATHS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def detect_chrome_major() -> int | None:
    """Baca versi Chrome yang terpasang (hindari mismatch chromedriver).
    Windows: chrome.exe --version tidak mencetak apa pun → baca nama folder
    Application/<versi>. Fallback --version untuk Linux/macOS."""
    exe = shutil.which("chrome") or next(
        (p for p in _CHROME_PATHS if os.path.exists(p)), None)
    if not exe:
        return None
    # 1) folder versi di samping chrome.exe (layout standar Windows)
    ver_dirs = [d for d in os.listdir(os.path.dirname(exe))
                if re.fullmatch(r"\d+(\.\d+){3}", d)]
    if ver_dirs:
        return int(ver_dirs[0].split(".")[0])
    # 2) fallback: --version (Linux/macOS)
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                             timeout=15)
        m = re.search(r"(\d+)\.", out.stdout)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def build_chrome_args(profile_dir: str, server_arg: str | None, headless: bool) -> list[str]:
    args = list(BASE_ARGS) + [f"--user-data-dir={profile_dir}", "--lang=en-US"]
    if server_arg:
        args.append(f"--proxy-server={server_arg}")
    if headless:
        args.append("--headless=new")
    return args


def apply_cdp_emulation(driver, profile: DeviceProfile) -> None:
    """Terapkan mobile emulation + injeksi JS spoof ke driver yang sudah jalan."""
    driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
        "width": profile.screen_width,
        "height": profile.screen_height,
        "deviceScaleFactor": profile.pixel_ratio,
        "mobile": True,
    })
    driver.execute_cdp_cmd("Emulation.setTouchEmulationEnabled", {
        "enabled": True, "maxTouchPoints": 5,
    })
    driver.execute_cdp_cmd("Network.setUserAgentOverride", {
        "userAgent": profile.user_agent,
        "platform": "Android",
    })
    driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {
        "source": profile.navigator_overrides_js(),
    })


def make_options(args_list: list[str]):
    """Bikin uc.ChromeOptions dari daftar argumen string."""
    opts = uc.ChromeOptions()
    for a in args_list:
        opts.add_argument(a)
    return opts


def add_proxy_extension(options, runtime: ProxyRuntime) -> None:
    """Attach a per-job authenticated proxy extension when required."""
    if runtime.extension_dir is not None:
        options.add_argument(f"--load-extension={runtime.extension_dir}")


def build_driver(
    options,
    profile: DeviceProfile | None = None,
    *,
    chrome_major: int | None = None,
):
    """Launch Chrome dengan options terisi + terapkan emulasi."""
    version_main = chrome_major if chrome_major is not None else detect_chrome_major()
    if profile is None:
        profile = create_device_profile(chrome_major=version_main)
    elif version_main is not None and profile.chrome_major != version_main:
        profile = profile.with_chrome_major(version_main)
    driver = (uc.Chrome(options=options, version_main=version_main)
              if version_main else uc.Chrome(options=options))
    try:
        apply_cdp_emulation(driver, profile)
    except BaseException:
        try:
            driver.quit()
        except BaseException:
            pass
        raise
    return driver
