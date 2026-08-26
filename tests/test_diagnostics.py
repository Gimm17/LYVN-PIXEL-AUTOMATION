import hashlib
import os
from datetime import datetime, timedelta, timezone

from services.diagnostics import (
    cleanup_debug_artifacts,
    dump_browser_debug,
    sanitize_html,
)


class RecordingDriver:
    page_source = '<input type="password" value="secret"><div>token=abc123</div>'

    def save_screenshot(self, path):
        with open(path, "wb") as screenshot:
            screenshot.write(b"png")
        return True


class ScreenshotFailureDriver(RecordingDriver):
    def save_screenshot(self, path):
        raise RuntimeError("screenshot unavailable")


def test_sanitize_html_removes_password_and_token_values():
    html = '<input type="password" value="secret"><div>token=abc123</div>'

    cleaned = sanitize_html(html)

    assert "secret" not in cleaned
    assert "abc123" not in cleaned
    assert "[REDACTED]" in cleaned


def test_sanitize_html_removes_authorization_values():
    cleaned = sanitize_html("authorization: Bearer a-secret-value")

    assert "a-secret-value" not in cleaned
    assert cleaned == "authorization: [REDACTED]"


def test_sanitize_html_redacts_hidden_and_token_named_input_values():
    html = (
        '<input value="hidden-secret" type="hidden" name="csrf">'
        '<input type="text" value="token-secret" name="access_token">'
        '<input name="display_name" value="Alice">'
    )

    cleaned = sanitize_html(html)

    assert "hidden-secret" not in cleaned
    assert "token-secret" not in cleaned
    assert cleaned.count('[REDACTED]') == 2
    assert 'value="Alice"' in cleaned


def test_dump_browser_debug_writes_safe_names_and_sanitized_page_source(tmp_path):
    artifacts = dump_browser_debug(
        RecordingDriver(),
        "job/42",
        "LOGIN FAILED",
        tmp_path,
    )

    assert {path.suffix for path in artifacts} == {".html", ".png"}
    assert all(path.parent == tmp_path for path in artifacts)
    assert all("/" not in path.name and " " not in path.name for path in artifacts)
    html_path = next(path for path in artifacts if path.suffix == ".html")
    html = html_path.read_text(encoding="utf-8")
    assert "secret" not in html
    assert "abc123" not in html


def test_dump_browser_debug_keeps_page_source_when_screenshot_fails(tmp_path):
    artifacts = dump_browser_debug(
        ScreenshotFailureDriver(),
        "job-42",
        "LOGIN_FAILED",
        tmp_path,
    )

    assert [path.suffix for path in artifacts] == [".html"]


def test_dump_browser_debug_hashes_email_shaped_identifiers(tmp_path):
    job_id = "alice@example.test"
    error_code = "LOGIN_FAILED"

    artifacts = dump_browser_debug(RecordingDriver(), job_id, error_code, tmp_path)

    expected_job = hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:20]
    expected_error = hashlib.sha256(error_code.encode("utf-8")).hexdigest()[:20]
    assert all(expected_job in artifact.name for artifact in artifacts)
    assert all(expected_error in artifact.name for artifact in artifacts)
    assert all("alice" not in artifact.name for artifact in artifacts)
    assert all("example" not in artifact.name for artifact in artifacts)


def test_cleanup_removes_only_expired_debug_files(tmp_path):
    old = tmp_path / "job_ERR_1.html"
    fresh = tmp_path / "job_ERR_2.png"
    unrelated = tmp_path / "notes.txt"
    old.write_text("old")
    fresh.write_bytes(b"fresh")
    unrelated.write_text("keep")
    cutoff = datetime.now(timezone.utc) - timedelta(days=10)
    os.utime(old, (cutoff.timestamp(), cutoff.timestamp()))
    os.utime(unrelated, (cutoff.timestamp(), cutoff.timestamp()))

    assert cleanup_debug_artifacts(tmp_path, 7) == 1
    assert not old.exists()
    assert fresh.exists()
    assert unrelated.exists()
