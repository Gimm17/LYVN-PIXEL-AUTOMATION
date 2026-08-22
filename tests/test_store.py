import base64
from cryptography.fernet import Fernet
from core.store import AccountStore

KEY = base64.urlsafe_b64encode(b"a" * 32).decode()

def make_store(tmp_path):
    return AccountStore(tmp_path / "accounts.json", KEY)

def test_upsert_and_get(tmp_path):
    s = make_store(tmp_path)
    s.upsert("a@gmail.com", {"password": "pw", "status": "created"})
    acc = s.get("a@gmail.com")
    assert acc["password"] == "pw" and acc["status"] == "created"

def test_upsert_merges_fields(tmp_path):
    s = make_store(tmp_path)
    s.upsert("a@x.com", {"status": "new"})
    s.upsert("a@x.com", {"password": "p1"})
    acc = s.get("a@x.com")
    assert acc["status"] == "new" and acc["password"] == "p1"

def test_file_is_encrypted(tmp_path):
    s = make_store(tmp_path)
    s.upsert("secret@gmail.com", {"password": "topsecret"})
    raw = (tmp_path / "accounts.json").read_bytes()
    assert b"topsecret" not in raw and b"secret@gmail.com" not in raw

def test_list_and_delete(tmp_path):
    s = make_store(tmp_path)
    s.upsert("a@x.com", {}); s.upsert("b@x.com", {})
    assert set(s.list_emails()) == {"a@x.com", "b@x.com"}
    s.delete("a@x.com")
    assert s.list_emails() == ["b@x.com"]

def test_get_missing_returns_none(tmp_path):
    assert make_store(tmp_path).get("nope@x.com") is None

def test_wrong_key_raises_runtimeerror(tmp_path):
    s = make_store(tmp_path)
    s.upsert("a@x.com", {"k": "v"})
    other = AccountStore(tmp_path / "accounts.json",
                         base64.urlsafe_b64encode(b"b" * 32).decode())
    try:
        other.get("a@x.com")
        assert False, "should have raised"
    except RuntimeError:
        pass
