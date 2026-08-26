from unittest.mock import MagicMock

import pytest

import services.browser_factory as browser_factory
from core.proxy_manager import Proxy
from services.browser_factory import (
    add_proxy_extension,
    apply_cdp_emulation,
    build_chrome_args,
    make_options,
)
from services.device_simulator import create_device_profile
from services.proxy_transport import prepare_proxy_runtime


def test_chrome_args_contains_stealth_flags():
    args = build_chrome_args(profile_dir="C:/p", server_arg=None, headless=True)
    joined = " ".join(args)
    assert "--disable-blink-features=AutomationControlled" in joined
    assert "--user-data-dir=C:/p" in joined
    assert "--headless=new" in joined


def test_chrome_args_with_proxy():
    args = build_chrome_args(
        "C:/p", server_arg="http://1.2.3.4:8080", headless=False,
    )
    assert "--proxy-server=http://1.2.3.4:8080" in args
    assert not any(a.startswith("--headless") for a in args)


def test_authenticated_proxy_extension_keeps_secrets_out_of_chrome_args(tmp_path):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", "https")
    runtime = prepare_proxy_runtime(proxy, tmp_path, "job-1")
    args = build_chrome_args("C:/p", server_arg=runtime.server_arg, headless=False)
    options = make_options(args)

    add_proxy_extension(options, runtime)

    chrome_args = " ".join(options.arguments)
    assert f"--load-extension={runtime.extension_dir}" in options.arguments
    assert proxy.username not in chrome_args
    assert proxy.password not in chrome_args
    runtime.cleanup()


def test_apply_cdp_emulation_calls_commands():
    driver = MagicMock()
    d = create_device_profile()
    apply_cdp_emulation(driver, d)
    cmds = [c.args[0] for c in driver.execute_cdp_cmd.call_args_list]
    assert "Emulation.setDeviceMetricsOverride" in cmds
    assert "Emulation.setTouchEmulationEnabled" in cmds
    assert "Network.setUserAgentOverride" in cmds
    assert "Page.addScriptToEvaluateOnNewDocument" in cmds


def test_cdp_metrics_match_profile():
    driver = MagicMock()
    d = create_device_profile()
    apply_cdp_emulation(driver, d)
    metrics = driver.execute_cdp_cmd.call_args_list[0].args[1]
    assert metrics["width"] == d.screen_width
    assert metrics["height"] == d.screen_height
    assert metrics["deviceScaleFactor"] == d.pixel_ratio
    assert metrics["mobile"] is True
    ua_call = [c for c in driver.execute_cdp_cmd.call_args_list
               if c.args[0] == "Network.setUserAgentOverride"][0]
    assert ua_call.args[1]["userAgent"] == d.user_agent


def test_js_injection_uses_profile_overrides():
    driver = MagicMock()
    d = create_device_profile()
    apply_cdp_emulation(driver, d)
    js_call = [c for c in driver.execute_cdp_cmd.call_args_list
               if c.args[0] == "Page.addScriptToEvaluateOnNewDocument"][0]
    assert "navigator.webdriver" in js_call.args[1]["source"]


def test_build_driver_uses_detected_chrome_major_for_generated_profile(monkeypatch):
    driver = MagicMock()
    options = MagicMock()
    monkeypatch.setattr(browser_factory, "detect_chrome_major", lambda: 137)
    monkeypatch.setattr(browser_factory.uc, "Chrome", MagicMock(return_value=driver))

    browser_factory.build_driver(options, profile=None)

    browser_factory.uc.Chrome.assert_called_once_with(
        options=options,
        version_main=137,
    )
    ua_calls = [
        call
        for call in driver.execute_cdp_cmd.call_args_list
        if call.args[0] == "Network.setUserAgentOverride"
    ]
    assert "Chrome/137." in ua_calls[0].args[1]["userAgent"]


def test_build_driver_uses_explicit_chrome_major(monkeypatch):
    driver = MagicMock()
    monkeypatch.setattr(browser_factory, "detect_chrome_major", MagicMock(return_value=140))
    monkeypatch.setattr(browser_factory.uc, "Chrome", MagicMock(return_value=driver))

    browser_factory.build_driver(MagicMock(), profile=None, chrome_major=135)

    browser_factory.detect_chrome_major.assert_not_called()
    assert browser_factory.uc.Chrome.call_args.kwargs["version_main"] == 135
    ua_calls = [
        call
        for call in driver.execute_cdp_cmd.call_args_list
        if call.args[0] == "Network.setUserAgentOverride"
    ]
    assert "Chrome/135." in ua_calls[0].args[1]["userAgent"]


def test_build_driver_normalizes_supplied_profile_to_detected_major(monkeypatch):
    driver = MagicMock()
    profile = create_device_profile(chrome_major=134)
    monkeypatch.setattr(browser_factory, "detect_chrome_major", lambda: 138)
    monkeypatch.setattr(browser_factory.uc, "Chrome", MagicMock(return_value=driver))

    browser_factory.build_driver(MagicMock(), profile=profile)

    ua_calls = [
        call
        for call in driver.execute_cdp_cmd.call_args_list
        if call.args[0] == "Network.setUserAgentOverride"
    ]
    assert "Chrome/138." in ua_calls[0].args[1]["userAgent"]
    script_calls = [
        call
        for call in driver.execute_cdp_cmd.call_args_list
        if call.args[0] == "Page.addScriptToEvaluateOnNewDocument"
    ]
    assert "version: '138'" in script_calls[0].args[1]["source"]


def test_build_driver_quits_chrome_when_cdp_initialization_fails(monkeypatch):
    driver = MagicMock()
    failure = RuntimeError("CDP initialization failed")
    monkeypatch.setattr(
        browser_factory.uc,
        "Chrome",
        MagicMock(return_value=driver),
    )
    monkeypatch.setattr(
        browser_factory,
        "apply_cdp_emulation",
        MagicMock(side_effect=failure),
    )

    with pytest.raises(RuntimeError) as exc_info:
        browser_factory.build_driver(
            MagicMock(),
            profile=create_device_profile(chrome_major=135),
            chrome_major=135,
        )

    assert exc_info.value is failure
    driver.quit.assert_called_once_with()
