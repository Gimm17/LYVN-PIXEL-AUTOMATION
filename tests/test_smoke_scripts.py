from urllib.parse import urlparse

from core.profile_paths import profile_path_for
from scripts import smoke_runtime, smoke_stealth


def test_runtime_smoke_is_local_and_prints_only_pass_lines(capsys):
    assert smoke_runtime.main() == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines
    assert all(line.startswith("PASS:") for line in lines)
    output = "\n".join(lines).lower()
    assert "smoke-secret-marker" not in output
    assert "fernet" not in output


def test_browser_smoke_uses_only_non_google_target_and_canonical_profile():
    assert urlparse(smoke_stealth.DIAGNOSTIC_URL).hostname == "bot.sannysoft.com"
    profile_name = profile_path_for(smoke_stealth.SMOKE_ACCOUNT_KEY).name
    assert profile_name.startswith("profile_")
    assert "browser-smoke" not in profile_name
