"""Transactional encrypted SQLite storage for automation accounts."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from cryptography.fernet import Fernet, InvalidToken

from core.profile_paths import canonical_account_key
from core.store import AccountStore


class AccountRepository:
    """Persist account payloads encrypted at rest in a SQLite database."""

    def __init__(self, db_path: Path, key_b64: str):
        self._db_path = Path(db_path)
        self._key_b64 = key_b64
        self._fernet = Fernet(self._key_b64.encode())
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _initialize(self) -> None:
        conn = self._connect()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS accounts (
                    email TEXT PRIMARY KEY,
                    encrypted_payload BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _timestamp() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _encrypt(self, payload: dict) -> bytes:
        return self._fernet.encrypt(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )

    def _decrypt(self, token: bytes) -> dict:
        try:
            payload = json.loads(self._fernet.decrypt(token).decode("utf-8"))
        except (InvalidToken, UnicodeDecodeError, ValueError, TypeError) as exc:
            raise RuntimeError("Gagal membaca account repository (key salah / data korup)") from exc
        if not isinstance(payload, dict):
            raise RuntimeError("Gagal membaca account repository (payload bukan object)")
        return payload

    def _upsert_in_transaction(
        self, conn: sqlite3.Connection, email: str, fields: dict
    ) -> dict:
        if not isinstance(fields, dict):
            raise TypeError("fields must be a dictionary")
        email = canonical_account_key(email)

        row = conn.execute(
            "SELECT encrypted_payload, revision FROM accounts WHERE email = ?", (email,)
        ).fetchone()
        current = self._decrypt(row["encrypted_payload"]) if row else {}
        current.update(fields)
        encrypted_payload = self._encrypt(current)
        now = self._timestamp()

        if row is None:
            conn.execute(
                """
                INSERT INTO accounts
                    (email, encrypted_payload, created_at, updated_at, revision)
                VALUES (?, ?, ?, ?, ?)
                """,
                (email, encrypted_payload, now, now, 1),
            )
        else:
            conn.execute(
                """
                UPDATE accounts
                SET encrypted_payload = ?, updated_at = ?, revision = revision + 1
                WHERE email = ?
                """,
                (encrypted_payload, now, email),
            )
        return current

    def upsert(self, email: str, fields: dict) -> dict:
        with self._write_transaction() as conn:
            return self._upsert_in_transaction(conn, email, fields)

    def get(self, email: str) -> dict | None:
        email = canonical_account_key(email)
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT encrypted_payload FROM accounts WHERE email = ?", (email,)
            ).fetchone()
            return self._decrypt(row["encrypted_payload"]) if row else None
        finally:
            conn.close()

    def list_emails(self) -> list[str]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT email FROM accounts ORDER BY email").fetchall()
            return [row["email"] for row in rows]
        finally:
            conn.close()

    def delete(self, email: str) -> None:
        email = canonical_account_key(email)
        with self._write_transaction() as conn:
            conn.execute("DELETE FROM accounts WHERE email = ?", (email,))

    def find_by_status(self, status: str) -> list[str]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT email, encrypted_payload FROM accounts ORDER BY email"
            ).fetchall()
            return [
                row["email"]
                for row in rows
                if self._decrypt(row["encrypted_payload"]).get("status") == status
            ]
        finally:
            conn.close()

    def migrate_legacy_json(self, legacy_path: Path) -> int:
        """Back up and import a legacy AccountStore exactly once."""
        legacy_path = Path(legacy_path)
        if self._is_legacy_migrated():
            return 0
        if not legacy_path.exists():
            return 0

        backup_path = legacy_path.with_name(f"{legacy_path.name}.migrated.bak")
        if backup_path.exists():
            raise FileExistsError(f"Backup migrasi sudah ada: {backup_path}")

        moved_to_backup = False
        try:
            legacy_path.replace(backup_path)
            moved_to_backup = True

            legacy_accounts = AccountStore(backup_path, self._key_b64)._load()
            if not isinstance(legacy_accounts, dict):
                raise RuntimeError("Gagal migrasi legacy store: data bukan object")
            canonical_accounts = {}
            for email, fields in legacy_accounts.items():
                canonical_email = canonical_account_key(email)
                if canonical_email in canonical_accounts:
                    raise RuntimeError(
                        "Legacy account migration has a canonical email collision"
                    )
                canonical_accounts[canonical_email] = fields

            with self._write_transaction() as conn:
                migrated = conn.execute(
                    "SELECT 1 FROM metadata WHERE key = ?",
                    ("legacy_json_migrated",),
                ).fetchone()
                if not migrated:
                    for email, fields in canonical_accounts.items():
                        existing = conn.execute(
                            "SELECT 1 FROM accounts WHERE email = ?",
                            (email,),
                        ).fetchone()
                        if existing:
                            raise RuntimeError(
                                "Legacy account migration has a canonical email collision"
                            )
                        self._upsert_in_transaction(conn, email, fields)

                    conn.execute(
                        "INSERT INTO metadata (key, value) VALUES (?, ?)",
                        ("legacy_json_migrated", self._timestamp()),
                    )
        except Exception:
            if moved_to_backup and backup_path.exists():
                backup_path.replace(legacy_path)
            raise

        if migrated:
            backup_path.replace(legacy_path)
            return 0
        return len(canonical_accounts)

    def _is_legacy_migrated(self) -> bool:
        conn = self._connect()
        try:
            return bool(
                conn.execute(
                    "SELECT 1 FROM metadata WHERE key = ?", ("legacy_json_migrated",)
                ).fetchone()
            )
        finally:
            conn.close()
