from concurrent.futures import ThreadPoolExecutor
import sqlite3
from pathlib import Path

from cryptography.fernet import Fernet
import pytest

from core.account_repository import AccountRepository
from core.store import AccountStore


def repo(tmp_path):
    return AccountRepository(tmp_path / "accounts.db", Fernet.generate_key().decode())


def test_repository_merges_fields_and_hides_payload(tmp_path):
    repository = repo(tmp_path)

    repository.upsert("a@example.com", {"password": "secret", "status": "existing"})
    repository.upsert("a@example.com", {"checkout_url": "https://payments.google.com/x"})

    account = repository.get("a@example.com")
    assert account["password"] == "secret"
    assert account["checkout_url"].startswith("https://")
    assert b"secret" not in (tmp_path / "accounts.db").read_bytes()


def test_upsert_returns_merged_payload_and_tracks_revision(tmp_path):
    repository = repo(tmp_path)
    repository.upsert("a@example.com", {"status": "created"})

    assert repository.upsert("a@example.com", {"password": "secret"}) == {
        "password": "secret",
        "status": "created",
    }
    with sqlite3.connect(tmp_path / "accounts.db") as conn:
        revision, created_at, updated_at = conn.execute(
            "SELECT revision, created_at, updated_at FROM accounts WHERE email = ?",
            ("a@example.com",),
        ).fetchone()
    assert revision == 2
    assert created_at.endswith("+00:00")
    assert updated_at.endswith("+00:00")


def test_repository_lists_and_deletes_accounts(tmp_path):
    repository = repo(tmp_path)

    repository.upsert("b@example.com", {"status": "created"})
    repository.upsert("a@example.com", {"status": "created"})

    assert repository.list_emails() == ["a@example.com", "b@example.com"]
    repository.delete("a@example.com")
    assert repository.get("a@example.com") is None
    assert repository.list_emails() == ["b@example.com"]


def test_repository_canonicalizes_every_email_operation(tmp_path):
    repository = repo(tmp_path)

    repository.upsert(" User@Example.COM ", {"status": "existing"})

    assert repository.list_emails() == ["user@example.com"]
    assert repository.get("USER@example.com")["status"] == "existing"
    repository.delete(" USER@EXAMPLE.COM ")
    assert repository.get("user@example.com") is None


def test_concurrent_updates_do_not_drop_fields(tmp_path):
    repository = repo(tmp_path)
    repository.upsert("a@example.com", {"status": "existing"})

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: repository.upsert("a@example.com", {f"k{i}": i}), range(8)))

    account = repository.get("a@example.com")
    assert all(account[f"k{i}"] == i for i in range(8))


def test_find_by_status_returns_sorted_matching_emails(tmp_path):
    repository = repo(tmp_path)
    repository.upsert("b@example.com", {"status": "incomplete"})
    repository.upsert("a@example.com", {"status": "incomplete"})
    repository.upsert("c@example.com", {"status": "created"})

    assert repository.find_by_status("incomplete") == ["a@example.com", "b@example.com"]


def test_legacy_json_migrates_once_and_is_backed_up(tmp_path):
    key = Fernet.generate_key().decode()
    legacy = tmp_path / "accounts.json"
    AccountStore(legacy, key).upsert("old@example.com", {"password": "pw"})
    repository = AccountRepository(tmp_path / "accounts.db", key)

    assert repository.migrate_legacy_json(legacy) == 1
    assert repository.get("old@example.com")["password"] == "pw"
    assert not legacy.exists()
    assert (tmp_path / "accounts.json.migrated.bak").exists()
    with sqlite3.connect(tmp_path / "accounts.db") as conn:
        assert conn.execute(
            "SELECT value FROM metadata WHERE key = ?", ("legacy_json_migrated",)
        ).fetchone()
    assert repository.migrate_legacy_json(legacy) == 0


def test_failed_migration_leaves_legacy_file_untouched(tmp_path):
    legacy = tmp_path / "accounts.json"
    legacy.write_bytes(b"not-fernet")
    repository = repo(tmp_path)

    with pytest.raises(RuntimeError):
        repository.migrate_legacy_json(legacy)

    assert legacy.read_bytes() == b"not-fernet"


def test_legacy_migration_rejects_canonical_email_collisions(tmp_path):
    key = Fernet.generate_key().decode()
    legacy = tmp_path / "accounts.json"
    store = AccountStore(legacy, key)
    store.upsert("User@Example.com", {"status": "first"})
    store.upsert(" user@example.COM ", {"status": "second"})
    original = legacy.read_bytes()
    repository = AccountRepository(tmp_path / "accounts.db", key)

    with pytest.raises(RuntimeError, match="collision"):
        repository.migrate_legacy_json(legacy)

    assert legacy.read_bytes() == original
    assert repository.list_emails() == []


def test_failed_legacy_backup_move_leaves_database_and_source_unchanged(
    tmp_path, monkeypatch
):
    key = Fernet.generate_key().decode()
    legacy = tmp_path / "accounts.json"
    backup = tmp_path / "accounts.json.migrated.bak"
    AccountStore(legacy, key).upsert("old@example.com", {"password": "pw"})
    original_contents = legacy.read_bytes()
    repository = AccountRepository(tmp_path / "accounts.db", key)
    real_replace = Path.replace

    def fail_initial_backup_move(source, target):
        if source == legacy and Path(target) == backup:
            raise OSError("backup path is unavailable")
        return real_replace(source, target)

    monkeypatch.setattr(Path, "replace", fail_initial_backup_move)

    with pytest.raises(OSError, match="backup path is unavailable"):
        repository.migrate_legacy_json(legacy)

    assert legacy.read_bytes() == original_contents
    assert not backup.exists()
    assert repository.get("old@example.com") is None
    with sqlite3.connect(tmp_path / "accounts.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone() == (0,)
        assert conn.execute(
            "SELECT value FROM metadata WHERE key = ?", ("legacy_json_migrated",)
        ).fetchone() is None
