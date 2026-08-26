from core.proxy_manager import ProxyManager, parse_proxy_line


def make_manager(tmp_path, contents, **kwargs):
    path = tmp_path / "proxies.txt"
    path.write_text(contents, encoding="utf-8")
    manager = ProxyManager(path, **kwargs)
    manager.reload()
    return manager


def test_parse_host_port_user_pass():
    p = parse_proxy_line("1.2.3.4:8080:user:pass")
    assert p.host == "1.2.3.4" and p.port == 8080 and p.username == "user" and p.password == "pass"
    assert p.scheme == "http"

def test_parse_userpass_at_host():
    p = parse_proxy_line("user:pass@5.6.7.8:3128")
    assert p.host == "5.6.7.8" and p.username == "user" and p.password == "pass"

def test_parse_scheme_url():
    p = parse_proxy_line("socks5://u:p@9.9.9.9:1080")
    assert p.scheme == "socks5" and p.host == "9.9.9.9" and p.port == 1080

def test_parse_invalid_returns_none():
    assert parse_proxy_line("bukan-proxy") is None

def test_rotation_and_quarantine(tmp_path):
    mgr = make_manager(tmp_path, "1.1.1.1:80\n2.2.2.2:80\n3.3.3.3:80\n")
    first = mgr.acquire("acc1")
    assert first is not None
    # sticky: akun sama dapat proxy sama
    assert mgr.acquire("acc1").host == first.host
    # 3x gagal -> quarantine
    for _ in range(3):
        mgr.report_failure(first)
    assert mgr.quarantined(first) is True
    # akun lain tidak dapat proxy yang di-quarantine
    assert mgr.acquire("acc2").host != first.host


def test_quarantine_expires(monkeypatch, tmp_path):
    now = [1000.0]
    monkeypatch.setattr("core.proxy_manager.time.time", lambda: now[0])
    mgr = make_manager(
        tmp_path,
        "1.1.1.1:80\n2.2.2.2:80\n",
        cooldown_seconds=10,
        quarantine_seconds=60,
    )
    proxy = mgr.acquire("account")
    for _ in range(3):
        mgr.report_failure(proxy)
    assert mgr.quarantined(proxy) is True

    now[0] += mgr.QUARANTINE_SECONDS + 1

    assert mgr.quarantined(proxy) is False


def test_non_transport_failure_does_not_penalize_proxy(tmp_path):
    mgr = make_manager(tmp_path, "1.1.1.1:80\n")
    proxy = mgr.acquire("account")

    mgr.report_failure(proxy, penalize=False)

    assert proxy.fails == 0
    assert proxy.cooldown_until == 0.0
    assert proxy.quarantine_until == 0.0


def test_success_clears_proxy_health_timestamps(monkeypatch, tmp_path):
    monkeypatch.setattr("core.proxy_manager.time.time", lambda: 1000.0)
    mgr = make_manager(tmp_path, "1.1.1.1:80\n")
    proxy = mgr.acquire("account")
    for _ in range(3):
        mgr.report_failure(proxy)

    mgr.report_success(proxy)

    assert proxy.fails == 0
    assert proxy.cooldown_until == 0.0
    assert proxy.quarantine_until == 0.0
