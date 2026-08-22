"""Smoke test stealth TANPA menyentuh Google:
launch Chrome → buka bot.sannysoft.com → screenshot → cek navigator.webdriver."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import config
from core.proxy_manager import ProxyManager
from services.browser_factory import build_chrome_args, build_driver, make_options
from services.device_simulator import create_device_profile


def main():
    mgr = ProxyManager(config.PROXIES_FILE)
    mgr.reload()
    proxy = mgr.acquire("smoke")
    dev = create_device_profile()
    print("UA  :", dev.user_agent)
    print("IMEI:", dev.imei)
    if proxy:
        print("Proxy:", proxy.masked)
    else:
        print("Proxy: (tanpa proxy — IP langsung)")
    args_list = build_chrome_args(str(config.PROFILES_DIR / "profile_smoke"),
                                  proxy.server_arg if proxy else None,
                                  headless=False)  # visible supaya bisa dilihat
    driver = build_driver(make_options(args_list), dev)
    try:
        driver.get("https://bot.sannysoft.com/")
        time.sleep(8)
        wd = driver.execute_script("return navigator.webdriver")
        ua = driver.execute_script("return navigator.userAgent")
        gpu = driver.execute_script(
            "const c = document.createElement('canvas');"
            "const gl = c.getContext('webgl');"
            "return gl ? gl.getParameter(37446) : 'no-webgl';")
        print("navigator.webdriver =", wd, "(harus None/undefined)")
        print("navigator.userAgent =", ua)
        print("WebGL renderer      =", gpu, "(harus Adreno (TM) 750)")
        shot = config.LOGS_DIR / "smoke_stealth.png"
        driver.save_screenshot(str(shot))
        print("Screenshot:", shot)
        assert wd in (None, False, "undefined"), "webdriver TERDETEKSI!"
        assert "Adreno" in str(gpu), "WebGL spoof tidak aktif!"
        print("OK - stealth aktif")
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
