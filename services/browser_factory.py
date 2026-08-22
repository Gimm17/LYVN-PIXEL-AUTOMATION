"""Factory undetected-chromedriver dengan CDP mobile emulation Pixel 10 Pro."""
import undetected_chromedriver as uc

from services.device_simulator import DeviceProfile

BASE_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--window-size=400,900",
]


def build_chrome_args(profile_dir: str, proxy_server: str | None, headless: bool) -> list[str]:
    args = list(BASE_ARGS) + [f"--user-data-dir={profile_dir}", "--lang=en-US"]
    if proxy_server:
        args.append(f"--proxy-server={proxy_server}")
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


def build_driver(options, profile: DeviceProfile):
    """Launch Chrome dengan options terisi + terapkan emulasi."""
    driver = uc.Chrome(options=options)
    apply_cdp_emulation(driver, profile)
    return driver
