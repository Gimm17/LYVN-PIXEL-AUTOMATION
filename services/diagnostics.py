"""Safe browser failure artifacts for local troubleshooting."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path


_INPUT_TAG_RE = re.compile(r"<input\b[^>]*>", re.IGNORECASE)
_PASSWORD_TYPE_RE = re.compile(
    r"\btype\s*=\s*(?:\"password\"|'password'|password\b)", re.IGNORECASE
)
_HIDDEN_TYPE_RE = re.compile(
    r"\btype\s*=\s*(?:\"hidden\"|'hidden'|hidden\b)", re.IGNORECASE
)
_SECRET_INPUT_ATTRIBUTE_RE = re.compile(
    r"\b(?:name|id|autocomplete)\s*=\s*(?:"
    r'"[^\"]*(?:token|password|passwd|secret|api[_-]?key|authorization|csrf|xsrf)[^\"]*"'
    r"|'[^']*(?:token|password|passwd|secret|api[_-]?key|authorization|csrf|xsrf)[^']*'"
    r"|[^\s>]*(?:token|password|passwd|secret|api[_-]?key|authorization|csrf|xsrf)[^\s>]*)",
    re.IGNORECASE,
)
_VALUE_RE = re.compile(
    r"\bvalue\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE
)
_QUERY_SECRET_RE = re.compile(
    r"\b(token|password)\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>&\"']+)",
    re.IGNORECASE,
)
_AUTHORIZATION_RE = re.compile(
    r"(\bauthorization\s*:\s*)[^\r\n<]+", re.IGNORECASE
)
_DEBUG_ARTIFACT_RE = re.compile(r"^[A-Za-z0-9._-]+_[A-Za-z0-9._-]+\.(?:html|png)$")


def sanitize_html(html: str) -> str:
    """Redact common credential-bearing values before browser HTML is stored."""
    def redact_sensitive_input(match: re.Match[str]) -> str:
        tag = match.group(0)
        if (
            _PASSWORD_TYPE_RE.search(tag)
            or _HIDDEN_TYPE_RE.search(tag)
            or _SECRET_INPUT_ATTRIBUTE_RE.search(tag)
        ):
            return _VALUE_RE.sub("value=\"[REDACTED]\"", tag)
        return tag

    sanitized = _INPUT_TAG_RE.sub(redact_sensitive_input, html)
    sanitized = _QUERY_SECRET_RE.sub(r"\1=[REDACTED]", sanitized)
    return _AUTHORIZATION_RE.sub(r"\1[REDACTED]", sanitized)


def _safe_artifact_component(value: str) -> str:
    sanitized = sanitize_html(str(value))
    return hashlib.sha256(sanitized.encode("utf-8")).hexdigest()[:20]


def dump_browser_debug(driver, job_id: str, error_code: str, logs_dir: Path) -> list[Path]:
    """Persist independently captured, redacted page source and screenshot artifacts."""
    directory = Path(logs_dir)
    directory.mkdir(parents=True, exist_ok=True)
    prefix = f"{_safe_artifact_component(job_id)}_{_safe_artifact_component(error_code)}"
    artifacts: list[Path] = []

    html_path = directory / f"{prefix}.html"
    try:
        html_path.write_text(sanitize_html(driver.page_source), encoding="utf-8")
        artifacts.append(html_path)
    except Exception:
        pass

    screenshot_path = directory / f"{prefix}.png"
    try:
        if driver.save_screenshot(str(screenshot_path)):
            artifacts.append(screenshot_path)
    except Exception:
        pass

    return artifacts


def cleanup_debug_artifacts(
    logs_dir: Path,
    retention_days: int,
    now: datetime | None = None,
) -> int:
    """Delete expired debug HTML and PNG artifacts, returning the removal count."""
    reference = now or datetime.now(timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    cutoff = reference - timedelta(days=retention_days)
    removed = 0

    for artifact in Path(logs_dir).glob("*"):
        if not artifact.is_file() or not _DEBUG_ARTIFACT_RE.fullmatch(artifact.name):
            continue
        modified = datetime.fromtimestamp(artifact.stat().st_mtime, timezone.utc)
        if modified < cutoff:
            artifact.unlink()
            removed += 1

    return removed
