"""Explicit Chrome proxy transport capabilities and per-job runtime state."""
import hashlib
import json
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from core.errors import AutomationError
from core.proxy_manager import Proxy

CLEANUP_ATTEMPTS = 3
CLEANUP_RETRY_DELAY_SECONDS = 0.05


def _remove_extension_dir(extension_dir: Path) -> None:
    for attempt in range(CLEANUP_ATTEMPTS):
        try:
            shutil.rmtree(extension_dir)
        except FileNotFoundError:
            return
        except OSError:
            pass
        if not extension_dir.exists():
            return
        if attempt < CLEANUP_ATTEMPTS - 1:
            time.sleep(CLEANUP_RETRY_DELAY_SECONDS)
    if extension_dir.exists():
        raise AutomationError(
            "PROXY_EXTENSION_CLEANUP_FAILED",
            "Proxy authentication files could not be removed.",
            retryable=False,
        ) from None


@dataclass(frozen=True)
class ProxyCapability:
    supported: bool
    mode: str
    reason: str = ""


@dataclass(frozen=True)
class ProxyRuntime:
    server_arg: str | None
    extension_dir: Path | None

    def cleanup(self) -> None:
        """Release resources created for this proxy runtime."""
        if self.extension_dir is not None:
            _remove_extension_dir(self.extension_dir)


def capability_for(proxy: Proxy | None) -> ProxyCapability:
    if proxy is None:
        return ProxyCapability(True, "direct")

    scheme = proxy.scheme.lower()
    authenticated = bool(proxy.username or proxy.password)
    if scheme in {"http", "https"}:
        mode = "auth-extension" if authenticated else "chrome-arg"
        return ProxyCapability(True, mode)
    if scheme == "socks5":
        if authenticated:
            return ProxyCapability(
                False,
                "unsupported",
                "Authenticated SOCKS5 proxies are not supported.",
            )
        return ProxyCapability(True, "chrome-arg")
    return ProxyCapability(False, "unsupported", "Proxy scheme is not supported.")


def prepare_proxy_runtime(
        proxy: Proxy | None, temp_root: Path, job_id: str) -> ProxyRuntime:
    capability = capability_for(proxy)
    if not capability.supported:
        raise AutomationError(
            "PROXY_AUTH_UNSUPPORTED",
            capability.reason,
            retryable=False,
        )
    if capability.mode == "direct":
        return ProxyRuntime(None, None)
    if capability.mode == "chrome-arg":
        return ProxyRuntime(proxy.server_arg, None)

    temp_root = Path(temp_root)
    temp_root.mkdir(parents=True, exist_ok=True)
    job_token = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:12]
    extension_dir = Path(tempfile.mkdtemp(
        prefix=f"proxy-{job_token}-",
        dir=temp_root,
    ))
    manifest = {
        "manifest_version": 3,
        "name": "LYVN Per-Job Proxy",
        "version": "1.0.0",
        "permissions": [
            "proxy",
            "storage",
            "webRequest",
            "webRequestAuthProvider",
        ],
        "host_permissions": ["<all_urls>"],
        "background": {"service_worker": "background.js"},
    }
    proxy_config = json.dumps({
        "mode": "fixed_servers",
        "rules": {
            "singleProxy": {
                "scheme": proxy.scheme.lower(),
                "host": proxy.host,
                "port": proxy.port,
            },
        },
    })
    credentials = json.dumps({
        "username": proxy.username,
        "password": proxy.password,
    })
    background_script = f"""\
const proxyConfig = {proxy_config};
const proxyCredentials = {credentials};
const MAX_AUTH_ATTEMPTS = 2;
const authAttempts = new Map();

chrome.proxy.settings.set({{value: proxyConfig, scope: "regular"}});

chrome.webRequest.onAuthRequired.addListener(
  (details, callback) => {{
    if (!details.isProxy) {{
      callback({{}});
      return;
    }}
    const attempts = authAttempts.get(details.requestId) || 0;
    if (attempts >= MAX_AUTH_ATTEMPTS) {{
      authAttempts.delete(details.requestId);
      callback({{cancel: true}});
      return;
    }}
    authAttempts.set(details.requestId, attempts + 1);
    callback({{authCredentials: proxyCredentials}});
  }},
  {{urls: ["<all_urls>"]}},
  ["asyncBlocking"]
);

const clearAuthAttempts = (details) => {{
  authAttempts.delete(details.requestId);
}};
chrome.webRequest.onCompleted.addListener(
  clearAuthAttempts,
  {{urls: ["<all_urls>"]}}
);
chrome.webRequest.onErrorOccurred.addListener(
  clearAuthAttempts,
  {{urls: ["<all_urls>"]}}
);
"""
    try:
        (extension_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2),
            encoding="utf-8",
        )
        (extension_dir / "background.js").write_text(
            background_script,
            encoding="utf-8",
        )
    except Exception:
        _remove_extension_dir(extension_dir)
        raise
    return ProxyRuntime(None, extension_dir)
