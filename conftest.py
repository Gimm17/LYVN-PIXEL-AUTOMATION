import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).parent))

from core.account_repository import AccountRepository
from tests.fakes import FakeBridge, ScriptedSignupDriver


@pytest.fixture
def repository(tmp_path):
    return AccountRepository(
        tmp_path / "accounts.db", Fernet.generate_key().decode()
    )


@pytest.fixture
def bridge():
    return FakeBridge()


@pytest.fixture
def scripted_driver():
    return ScriptedSignupDriver([
        (
            "https://accounts.google.com/signup/username",
            "input[name=Username]",
        ),
        (
            "https://accounts.google.com/signup/password",
            "input[name=Passwd]",
        ),
        ("https://myaccount.google.com/", "account-marker"),
    ])
