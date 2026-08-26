"""Probe identitas IP via ipwho.is (pola autopixel) + klasifikasi kasar ISP."""
import requests

from core.errors import AutomationError

DATACENTER_KEYWORDS = ("amazon", "google llc", "digitalocean", "ovh", "hetzner",
                       "linode", "vultr", "azure", "contabo", "datacamp")


def _proxy_network_failure() -> AutomationError:
    return AutomationError(
        "PROXY_NETWORK_FAILURE",
        "Proxy network check failed.",
        retryable=True,
        penalize_proxy=True,
    )


def probe_ip(proxy_url: str | None = None, timeout: float = 15.0) -> dict:
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    try:
        response = requests.get(
            "https://ipwho.is/",
            proxies=proxies,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise _proxy_network_failure() from None
    if not isinstance(payload, dict) or not payload.get("success"):
        raise _proxy_network_failure()
    return payload


def classify_geo(info: dict) -> str:
    """'ok' (residensial), 'datacenter', atau 'error'."""
    if not info.get("success"):
        return "error"
    isp = (info.get("connection") or {}).get("isp", "").lower()
    if any(k in isp for k in DATACENTER_KEYWORDS):
        return "datacenter"
    return "ok"
