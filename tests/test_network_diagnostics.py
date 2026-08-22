from services.network_diagnostics import classify_geo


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
