"""Probe identitas IP via ipwho.is (pola autopixel) + klasifikasi kasar ISP."""
import requests

DATACENTER_KEYWORDS = ("amazon", "google llc", "digitalocean", "ovh", "hetzner",
                       "linode", "vultr", "azure", "contabo", "datacamp")


def probe_ip(proxy_url: str | None = None, timeout: float = 15.0) -> dict:
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    r = requests.get("https://ipwho.is/", proxies=proxies, timeout=timeout)
    return r.json()


def classify_geo(info: dict) -> str:
    """'ok' (residensial), 'datacenter', atau 'error'."""
    if not info.get("success"):
        return "error"
    isp = (info.get("connection") or {}).get("isp", "").lower()
    if any(k in isp for k in DATACENTER_KEYWORDS):
        return "datacenter"
    return "ok"
