"""Pool proxy: parsing multi-format, rotasi, sticky per akun, cooldown & quarantine."""
import random
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass
class Proxy:
    host: str
    port: int
    username: str = ""
    password: str = ""
    scheme: str = "http"
    fails: int = 0
    cooldown_until: float = 0.0

    @property
    def url(self) -> str:
        auth = f"{self.username}:{self.password}@" if self.username else ""
        return f"{self.scheme}://{auth}{self.host}:{self.port}"

    @property
    def server_arg(self) -> str:
        """Format --proxy-server Chrome (tanpa auth; auth via forwarder bila perlu)."""
        return f"{self.scheme}://{self.host}:{self.port}"

    @property
    def masked(self) -> str:
        return f"{self.host}:{self.port} (auth)" if self.username else f"{self.host}:{self.port}"


def parse_proxy_line(line: str) -> Proxy | None:
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    try:
        if "://" in line:  # scheme://[user:pass@]host:port
            u = urlparse(line)
            if not u.hostname:
                return None
            return Proxy(u.hostname, u.port or 80, u.username or "", u.password or "", u.scheme)
        # host:port:user:pass dicek dulu agar password boleh mengandung '@'
        parts = line.split(":")
        if len(parts) >= 4:  # host:port:user:pass
            return Proxy(parts[0], int(parts[1]), parts[2], ":".join(parts[3:]))
        if "@" in line:  # user:pass@host:port
            auth, _, hp = line.rpartition("@")
            user, _, pwd = auth.partition(":")
            host, _, port = hp.partition(":")
            if not host:
                return None
            return Proxy(host, int(port), user, pwd)
        if len(parts) == 2:  # host:port
            return Proxy(parts[0], int(parts[1]))
    except (ValueError, AttributeError):
        return None
    return None


class ProxyManager:
    COOLDOWN_SECONDS = 90.0
    QUARANTINE_AFTER_FAILS = 3

    def __init__(self, path: Path):
        self._path = Path(path)
        self._proxies: list[Proxy] = []
        self._sticky: dict[str, Proxy] = {}
        self._lock = threading.Lock()

    def reload(self) -> int:
        """Muat ulang pool dari file; return jumlah entri unik."""
        if not self._path.exists():
            return 0
        seen, proxies = set(), []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            p = parse_proxy_line(line)
            if p and (p.host, p.port) not in seen:
                seen.add((p.host, p.port))
                proxies.append(p)
        with self._lock:
            self._proxies = proxies
            self._sticky.clear()
        return len(proxies)

    def _available(self) -> list[Proxy]:
        now = time.time()
        return [p for p in self._proxies if p.cooldown_until <= now and not self.quarantined(p)]

    def quarantined(self, p: Proxy) -> bool:
        return p.fails >= self.QUARANTINE_AFTER_FAILS

    def acquire(self, key: str | None = None) -> Proxy | None:
        """Ambil proxy: sticky untuk `key` bila masih sehat, selain itu rotasi acak."""
        with self._lock:
            if key and key in self._sticky:
                p = self._sticky[key]
                if p.cooldown_until <= time.time() and not self.quarantined(p):
                    return p
            avail = self._available()
            if not avail:
                return None
            p = random.choice(avail)
            if key:
                self._sticky[key] = p
            return p

    def report_failure(self, p: Proxy) -> None:
        with self._lock:
            p.fails += 1
            p.cooldown_until = time.time() + self.COOLDOWN_SECONDS

    def report_success(self, p: Proxy) -> None:
        with self._lock:
            p.fails = 0

    def release(self, key: str) -> None:
        with self._lock:
            self._sticky.pop(key, None)

    @property
    def stats(self) -> str:
        with self._lock:
            total = len(self._proxies)
            healthy = len(self._available())
            return f"{healthy}/{total} proxy sehat"
