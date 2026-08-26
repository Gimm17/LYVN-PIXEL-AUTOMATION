from services.device_simulator import create_device_profile

def test_imei_luhn_valid():
    d = create_device_profile()
    digits = [int(c) for c in d.imei]
    total = 0
    for i, dg in enumerate(reversed(digits)):
        if i % 2 == 1:
            dg *= 2
            if dg > 9:
                dg -= 9
        total += dg
    assert total % 10 == 0 and len(d.imei) == 15

def test_fields_randomized_each_call():
    a, b = create_device_profile(), create_device_profile()
    assert a.android_id != b.android_id
    assert a.user_agent != b.user_agent or a.build_id != b.build_id

def test_model_constants():
    d = create_device_profile()
    assert d.model == "Pixel 10 Pro"
    assert "Android 16" in d.user_agent or "Android 15" in d.user_agent
    assert d.screen_width == 390 and d.screen_height == 844

def test_js_overrides_contain_spoof():
    js = create_device_profile().navigator_overrides_js()
    assert "navigator.webdriver" in js
    assert "Adreno" in js          # WebGL spoof
    assert "maxTouchPoints" in js


def test_explicit_chrome_major_is_consistent_in_ua_and_client_hints():
    profile = create_device_profile(chrome_major=137)

    assert "Chrome/137." in profile.user_agent
    assert "version: '137'" in profile.navigator_overrides_js()
