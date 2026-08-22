"""Penyimpanan akun: file JSON tunggal, seluruh isi terenkripsi Fernet."""
import json
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class AccountStore:
    def __init__(self, path: Path, key_b64: str):
        self._path = Path(path)
        self._fernet = Fernet(key_b64.encode())
        self._lock = threading.Lock()

    def _load(self) -> dict:
        if not self._path.exists():
            return {}
        try:
            plain = self._fernet.decrypt(self._path.read_bytes())
            return json.loads(plain)
        except (InvalidToken, ValueError) as e:
            raise RuntimeError(f"Gagal membaca store (key salah / file korup): {e}") from e

    def _save(self, data: dict) -> None:
        blob = json.dumps(data, indent=2).encode()
        self._path.parent.mkdir(exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_bytes(self._fernet.encrypt(blob))
        tmp.replace(self._path)

    def upsert(self, email: str, fields: dict) -> None:
        with self._lock:
            data = self._load()
            entry = data.get(email, {})
            entry.update(fields)
            data[email] = entry
            self._save(data)

    def get(self, email: str) -> dict | None:
        with self._lock:
            return self._load().get(email)

    def list_emails(self) -> list[str]:
        with self._lock:
            return sorted(self._load().keys())

    def delete(self, email: str) -> None:
        with self._lock:
            data = self._load()
            data.pop(email, None)
            self._save(data)
