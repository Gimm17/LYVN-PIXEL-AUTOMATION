# Reliability Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make LYVN Pixel Automation secure, resumable, concurrency-safe, proxy-capability-aware, observable, and verifiable without completing a financial activation.

**Architecture:** Replace per-command encrypted JSON access and daemon threads with application-scoped services: a transactional encrypted SQLite repository, bounded `JobManager`, per-job `BridgeRegistry`, canonical profile paths, explicit proxy transports, and structured automation errors. Browser workflows remain synchronous inside managed executor workers, while Telegram handlers remain asynchronous and route progress through thread-safe callbacks.

**Tech Stack:** Python 3.10+, python-telegram-bot 21+, Selenium, undetected-chromedriver, sqlite3, cryptography/Fernet, pytest

**Spec:** `docs/superpowers/specs/2026-08-26-reliability-hardening-design.md`

## Global Constraints

- Keep existing Telegram command names compatible.
- Do not automate checkout completion, payment, activation, eligibility bypass, CAPTCHA solving, or bulk account creation.
- Use only the Python standard library and existing dependencies unless a task explicitly changes `requirements.txt`.
- Keep secrets out of logs, Telegram error messages, command-line arguments, filenames, and committed files.
- Use SQLite transactions and Fernet encryption for account payloads.
- Browser concurrency must be configurable from 1 through 4 and default to 1.
- All behavior changes follow red-green-refactor TDD.
- Live Google verification is deferred until automated and local smoke checks pass and the operator supplies credentials locally.

---

## File Structure

### New production files

- `core/errors.py` — stable error codes and sanitized automation exceptions.
- `core/account_repository.py` — encrypted SQLite account repository and legacy migration.
- `core/profile_paths.py` — normalized account keys and non-identifying profile paths.
- `core/job_manager.py` — bounded worker execution, job lifecycle, cancellation, and driver cleanup.
- `services/bridge_registry.py` — per-job challenge ownership and validation.
- `services/browser_waits.py` — multi-selector waits, clicks, and transition verification.
- `services/proxy_transport.py` — proxy capability checks and authenticated HTTP Chrome extension lifecycle.
- `services/diagnostics.py` — sanitized browser artifacts and retention cleanup.

### Modified production files

- `config.py` — strict runtime validation and new limits.
- `core/proxy_manager.py` — expiring quarantine and transport-only health penalties.
- `services/browser_factory.py` — `ProxyRuntime` integration and consistent UA version.
- `services/captcha_bridge.py` — compatibility wrapper or removal after registry migration.
- `services/google_login.py` — positive session validation and structured errors.
- `services/account_creator.py` — page-driven persisted signup state machine.
- `services/offer_claim.py` — strict checkout allowlist and structured failures.
- `handlers/common.py` — shared service access and authorization helpers.
- `handlers/auth_handlers.py` — repository injection and secret-message deletion.
- `handlers/create_handlers.py` — managed create/resume jobs.
- `handlers/claim_handlers.py` — managed claim jobs, challenge ownership, retry policy.
- `handlers/ui.py` — job-aware challenge keyboard and sanitized status formatting.
- `main.py` — service container, new commands, error handler, and shutdown.
- `.env.example`, `.gitignore`, `README.md` — configuration and operating documentation.

### New tests

- `tests/test_errors.py`
- `tests/test_account_repository.py`
- `tests/test_profile_paths.py`
- `tests/test_job_manager.py`
- `tests/test_bridge_registry.py`
- `tests/test_browser_waits.py`
- `tests/test_proxy_transport.py`
- `tests/test_diagnostics.py`
- `tests/test_handler_security.py`
- `tests/test_workflow_integration.py`

---

### Task 1: Strict Configuration and Structured Errors

**Files:**
- Create: `core/errors.py`
- Modify: `config.py`
- Modify: `.env.example`
- Test: `tests/test_errors.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces: `AutomationError(code: str, public_message: str, retryable: bool = False, penalize_proxy: bool = False)`.
- Produces: `config.validate_runtime_config() -> list[str]`.
- Produces: `MAX_BROWSER_WORKERS: int`, `DEBUG_ARTIFACT_RETENTION_DAYS: int`, `PROXY_COOLDOWN_SECONDS: int`, `PROXY_QUARANTINE_SECONDS: int`.

- [ ] **Step 1: Write failing error-model tests**

```python
from core.errors import AutomationError


def test_automation_error_exposes_only_public_message():
    err = AutomationError("INVALID_CREDENTIALS", "Login ditolak.")
    assert str(err) == "Login ditolak."
    assert err.code == "INVALID_CREDENTIALS"
    assert err.retryable is False
    assert err.penalize_proxy is False


def test_network_error_can_be_retryable_and_penalize_proxy():
    err = AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True)
    assert err.retryable is True
    assert err.penalize_proxy is True
```

- [ ] **Step 2: Run the error tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_errors.py -q`

Expected: collection fails because `core.errors` does not exist.

- [ ] **Step 3: Implement the minimal error type**

```python
class AutomationError(Exception):
    def __init__(self, code: str, public_message: str,
                 retryable: bool = False, penalize_proxy: bool = False):
        super().__init__(public_message)
        self.code = code
        self.public_message = public_message
        self.retryable = retryable
        self.penalize_proxy = penalize_proxy
```

- [ ] **Step 4: Run the error tests and verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest tests/test_errors.py -q`

Expected: all tests pass.

- [ ] **Step 5: Write failing runtime-validation tests**

```python
from cryptography.fernet import Fernet
import config


def test_runtime_config_requires_token_admin_and_persistent_key(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", set())
    monkeypatch.setattr(config, "ENCRYPTION_KEY", "")
    errors = config.validate_runtime_config()
    assert any("TELEGRAM_BOT_TOKEN" in item for item in errors)
    assert any("ADMIN_USER_IDS" in item for item in errors)
    assert any("ENCRYPTION_KEY" in item for item in errors)


def test_runtime_config_accepts_valid_required_values(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 1)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)
    assert config.validate_runtime_config() == []


def test_runtime_config_rejects_worker_limit_outside_one_to_four(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {123})
    monkeypatch.setattr(config, "ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "MAX_BROWSER_WORKERS", 5)
    monkeypatch.setattr(config, "DEBUG_ARTIFACT_RETENTION_DAYS", 7)
    assert any("MAX_BROWSER_WORKERS" in item for item in config.validate_runtime_config())
```

- [ ] **Step 6: Run the config tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_config.py -q`

Expected: failure because `validate_runtime_config` and new constants are missing.

- [ ] **Step 7: Implement strict configuration validation**

Add parsing:

```python
MAX_BROWSER_WORKERS = _env_int("MAX_BROWSER_WORKERS", 1)
DEBUG_ARTIFACT_RETENTION_DAYS = _env_int("DEBUG_ARTIFACT_RETENTION_DAYS", 7)
PROXY_COOLDOWN_SECONDS = _env_int("PROXY_COOLDOWN_SECONDS", 90)
PROXY_QUARANTINE_SECONDS = _env_int("PROXY_QUARANTINE_SECONDS", 300)


def validate_runtime_config() -> list[str]:
    from cryptography.fernet import Fernet
    errors = []
    if not TELEGRAM_BOT_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN wajib diisi")
    if not ADMIN_USER_IDS:
        errors.append("ADMIN_USER_IDS wajib berisi minimal satu admin")
    try:
        Fernet(ENCRYPTION_KEY.encode())
    except Exception:
        errors.append("ENCRYPTION_KEY wajib berupa Fernet key yang valid")
    if not 1 <= MAX_BROWSER_WORKERS <= 4:
        errors.append("MAX_BROWSER_WORKERS harus 1-4")
    if not 1 <= DEBUG_ARTIFACT_RETENTION_DAYS <= 30:
        errors.append("DEBUG_ARTIFACT_RETENTION_DAYS harus 1-30")
    return errors
```

Add the four new settings to `.env.example`; do not add secrets.

- [ ] **Step 8: Run focused and full tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_errors.py tests/test_config.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

Expected: all tests pass.

- [ ] **Step 9: Commit**

```powershell
git add core/errors.py config.py .env.example tests/test_errors.py tests/test_config.py
git commit -m "feat: validate runtime configuration and errors"
```

---

### Task 2: Transactional Encrypted Account Repository and Migration

**Files:**
- Create: `core/account_repository.py`
- Modify: `.gitignore`
- Test: `tests/test_account_repository.py`
- Keep: `core/store.py` as the legacy encrypted JSON reader used by migration tests.

**Interfaces:**
- Consumes: valid Fernet key from Task 1.
- Produces: `AccountRepository(db_path: Path, key_b64: str)` with `get`, `upsert`, `list_emails`, `delete`, `find_by_status`, and `migrate_legacy_json`.

- [ ] **Step 1: Write failing CRUD and encryption tests**

```python
from concurrent.futures import ThreadPoolExecutor
from cryptography.fernet import Fernet
from core.account_repository import AccountRepository


def repo(tmp_path):
    return AccountRepository(tmp_path / "accounts.db", Fernet.generate_key().decode())


def test_repository_merges_fields_and_hides_payload(tmp_path):
    repository = repo(tmp_path)
    repository.upsert("a@example.com", {"password": "secret", "status": "existing"})
    repository.upsert("a@example.com", {"checkout_url": "https://payments.google.com/x"})
    account = repository.get("a@example.com")
    assert account["password"] == "secret"
    assert account["checkout_url"].startswith("https://")
    raw = (tmp_path / "accounts.db").read_bytes()
    assert b"secret" not in raw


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
```

- [ ] **Step 2: Run repository tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_repository.py -q`

Expected: collection fails because `core.account_repository` is missing.

- [ ] **Step 3: Implement schema, encryption, and transactional merge**

Implement connections with `timeout=5`, `PRAGMA journal_mode=WAL`, `BEGIN IMMEDIATE`, encrypted JSON payloads, ISO-8601 UTC timestamps, and revision increments. The merge must read and update inside the same transaction:

```python
with self._connect() as conn:
    conn.execute("BEGIN IMMEDIATE")
    row = conn.execute(
        "SELECT encrypted_payload, revision FROM accounts WHERE email = ?", (email,)
    ).fetchone()
    current = self._decrypt(row[0]) if row else {}
    current.update(fields)
    encrypted = self._encrypt(current)
    # INSERT for a new row; UPDATE ... revision = revision + 1 otherwise.
```

- [ ] **Step 4: Verify CRUD and concurrency GREEN**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_repository.py -q`

Expected: CRUD, encryption, and concurrency tests pass.

- [ ] **Step 5: Write failing migration tests**

```python
from core.store import AccountStore


def test_legacy_json_migrates_once_and_is_backed_up(tmp_path):
    key = Fernet.generate_key().decode()
    legacy = tmp_path / "accounts.json"
    AccountStore(legacy, key).upsert("old@example.com", {"password": "pw"})
    repository = AccountRepository(tmp_path / "accounts.db", key)
    assert repository.migrate_legacy_json(legacy) == 1
    assert repository.get("old@example.com")["password"] == "pw"
    assert not legacy.exists()
    assert (tmp_path / "accounts.json.migrated.bak").exists()
    assert repository.migrate_legacy_json(legacy) == 0


def test_failed_migration_leaves_legacy_file_untouched(tmp_path):
    legacy = tmp_path / "accounts.json"
    legacy.write_bytes(b"not-fernet")
    repository = repo(tmp_path)
    with pytest.raises(RuntimeError):
        repository.migrate_legacy_json(legacy)
    assert legacy.read_bytes() == b"not-fernet"
```

- [ ] **Step 6: Run migration tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_repository.py -q`

Expected: failures because migration is missing.

- [ ] **Step 7: Implement idempotent transactional migration**

Read the legacy file through `AccountStore`, import all accounts in one SQLite transaction, write metadata key `legacy_json_migrated`, commit, then rename the source. On any exception, roll back and do not rename.

- [ ] **Step 8: Update `.gitignore`**

Add:

```gitignore
data/accounts.db
data/accounts.db-*
data/accounts.json.migrated.bak
proxy_extensions/
```

- [ ] **Step 9: Run focused and full tests**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_repository.py tests/test_store.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

Expected: all tests pass.

- [ ] **Step 10: Commit**

```powershell
git add core/account_repository.py .gitignore tests/test_account_repository.py
git commit -m "feat: add encrypted sqlite account repository"
```

---

### Task 3: Canonical Profiles and Sanitized Diagnostics

**Files:**
- Create: `core/profile_paths.py`
- Create: `services/diagnostics.py`
- Test: `tests/test_profile_paths.py`
- Test: `tests/test_diagnostics.py`

**Interfaces:**
- Produces: `canonical_account_key(email: str) -> str`.
- Produces: `profile_path_for(email: str, root: Path = config.PROFILES_DIR) -> Path`.
- Produces: `ProfileLease(profile_dir: Path)` with `acquire()` and `release()`.
- Produces: `dump_browser_debug(driver, job_id: str, error_code: str, logs_dir: Path) -> list[Path]`.
- Produces: `cleanup_debug_artifacts(logs_dir: Path, retention_days: int, now: datetime | None = None) -> int`.

- [ ] **Step 1: Write failing profile-path tests**

```python
from core.profile_paths import canonical_account_key, profile_path_for


def test_profile_path_is_stable_and_does_not_expose_email(tmp_path):
    first = profile_path_for(" User@Example.COM ", tmp_path)
    second = profile_path_for("user@example.com", tmp_path)
    assert first == second
    assert "user" not in first.name
    assert "example" not in first.name
    assert first.name.startswith("profile_")


def test_canonical_account_key_rejects_empty_value():
    with pytest.raises(ValueError):
        canonical_account_key("  ")


def test_profile_lease_blocks_second_process_owner(tmp_path):
    first = ProfileLease(tmp_path / "profile")
    second = ProfileLease(tmp_path / "profile")
    first.acquire()
    with pytest.raises(AutomationError) as exc:
        second.acquire()
    assert exc.value.code == "PROFILE_IN_USE"
    first.release()
    second.acquire()
    second.release()
```

- [ ] **Step 2: Verify profile tests RED, implement SHA-256 naming, then verify GREEN**

Run: `.venv\Scripts\python.exe -m pytest tests/test_profile_paths.py -q`

Implement normalization with `email.strip().lower()` and filename `profile_{sha256(key).hexdigest()[:20]}`. `ProfileLease` atomically creates `.lyvn.lock` with `os.open(..., os.O_CREAT | os.O_EXCL | os.O_WRONLY)`, records the current PID, and removes only its own lock on release. When a lock exists, `_pid_is_running(pid)` uses `ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)` on Windows and closes any returned handle; POSIX uses `os.kill(pid, 0)`. Remove a stale lock only when this check returns false.

Run the same command and expect all tests to pass.

- [ ] **Step 3: Write failing diagnostic tests**

```python
from datetime import datetime, timedelta, timezone
from services.diagnostics import sanitize_html, cleanup_debug_artifacts


def test_sanitize_html_removes_password_and_token_values():
    html = '<input type="password" value="secret"><div>token=abc123</div>'
    cleaned = sanitize_html(html)
    assert "secret" not in cleaned
    assert "abc123" not in cleaned
    assert "[REDACTED]" in cleaned


def test_cleanup_removes_only_expired_debug_files(tmp_path):
    old = tmp_path / "job_ERR_1.html"
    fresh = tmp_path / "job_ERR_2.png"
    old.write_text("old")
    fresh.write_bytes(b"fresh")
    cutoff = datetime.now(timezone.utc) - timedelta(days=10)
    os.utime(old, (cutoff.timestamp(), cutoff.timestamp()))
    assert cleanup_debug_artifacts(tmp_path, 7) == 1
    assert not old.exists() and fresh.exists()
```

- [ ] **Step 4: Verify diagnostics RED, implement sanitizer/dump/cleanup, then verify GREEN**

Use regexes for password input values, `token=`, `password=`, and `authorization:` patterns. Artifact names must use sanitized `job_id` and `error_code` only. Catch screenshot/page-source failures independently so one artifact can still be produced.

Run: `.venv\Scripts\python.exe -m pytest tests/test_diagnostics.py -q`

Expected: all tests pass.

- [ ] **Step 5: Run full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add core/profile_paths.py services/diagnostics.py tests/test_profile_paths.py tests/test_diagnostics.py
git commit -m "feat: canonicalize profiles and sanitize diagnostics"
```

---

### Task 4: Proxy Capabilities, Authentication Transport, and Expiring Health

**Files:**
- Create: `services/proxy_transport.py`
- Modify: `core/proxy_manager.py`
- Modify: `services/browser_factory.py`
- Modify: `services/network_diagnostics.py`
- Test: `tests/test_proxy_transport.py`
- Test: `tests/test_proxy_manager.py`
- Test: `tests/test_browser_factory.py`
- Test: `tests/test_network_diagnostics.py`

**Interfaces:**
- Produces: `ProxyCapability(supported: bool, mode: str, reason: str)`.
- Produces: `ProxyRuntime(server_arg: str | None, extension_dir: Path | None)` with `cleanup()`.
- Produces: `capability_for(proxy: Proxy | None) -> ProxyCapability`.
- Produces: `prepare_proxy_runtime(proxy: Proxy | None, temp_root: Path, job_id: str) -> ProxyRuntime`.
- Modifies: `ProxyManager.report_failure(proxy, *, penalize: bool = True)` and time-based quarantine.

- [ ] **Step 1: Write failing capability-matrix tests**

```python
from core.proxy_manager import Proxy
from services.proxy_transport import capability_for


@pytest.mark.parametrize("proxy,mode", [
    (None, "direct"),
    (Proxy("1.2.3.4", 8080), "chrome-arg"),
    (Proxy("1.2.3.4", 1080, scheme="socks5"), "chrome-arg"),
    (Proxy("1.2.3.4", 8080, "user", "pass", "http"), "auth-extension"),
])
def test_supported_proxy_modes(proxy, mode):
    result = capability_for(proxy)
    assert result.supported is True
    assert result.mode == mode


def test_authenticated_socks5_is_rejected_explicitly():
    proxy = Proxy("1.2.3.4", 1080, "user", "pass", "socks5")
    result = capability_for(proxy)
    assert result.supported is False
    assert "SOCKS5" in result.reason
```

- [ ] **Step 2: Verify capability tests RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_proxy_transport.py -q`

Expected: missing module failure.

- [ ] **Step 3: Implement capability types and plain proxy runtime**

Use frozen dataclasses. Direct mode produces no Chrome argument. Plain modes produce `proxy.server_arg`. Unsupported modes raise `AutomationError("PROXY_AUTH_UNSUPPORTED", ..., retryable=False)` from `prepare_proxy_runtime`.

- [ ] **Step 4: Write failing authenticated-extension lifecycle test**

```python
def test_authenticated_http_proxy_uses_extension_and_cleans_secrets(tmp_path):
    proxy = Proxy("proxy.example", 8080, "alice", "secret", "http")
    runtime = prepare_proxy_runtime(proxy, tmp_path, "job-1")
    assert runtime.server_arg is None
    manifest = json.loads((runtime.extension_dir / "manifest.json").read_text())
    script = (runtime.extension_dir / "background.js").read_text()
    assert manifest["manifest_version"] == 3
    assert "webRequestAuthProvider" in manifest["permissions"]
    assert "alice" in script and "secret" in script
    runtime.cleanup()
    assert not runtime.extension_dir.exists()
```

- [ ] **Step 5: Implement the per-job Manifest V3 extension**

Generate a manifest with `proxy`, `storage`, `webRequest`, and `webRequestAuthProvider` permissions. Generate a service worker that calls `chrome.proxy.settings.set` with fixed server host/port/scheme and returns the configured credentials only when `details.isProxy` is true. Use `json.dumps` for every inserted value so credentials cannot break JavaScript syntax. Never include credentials in `server_arg` or logs.

- [ ] **Step 6: Verify proxy transport GREEN**

Run: `.venv\Scripts\python.exe -m pytest tests/test_proxy_transport.py -q`

Expected: all capability and cleanup tests pass.

- [ ] **Step 7: Write failing expiring-health tests**

```python
def test_quarantine_expires(monkeypatch, tmp_path):
    now = [1000.0]
    monkeypatch.setattr("core.proxy_manager.time.time", lambda: now[0])
    mgr = make_manager(tmp_path, "1.1.1.1:80\n2.2.2.2:80\n")
    proxy = mgr.acquire("account")
    for _ in range(3):
        mgr.report_failure(proxy)
    assert mgr.quarantined(proxy) is True
    now[0] += mgr.QUARANTINE_SECONDS + 1
    assert mgr.quarantined(proxy) is False


def test_non_transport_failure_does_not_penalize_proxy(tmp_path):
    mgr = make_manager(tmp_path, "1.1.1.1:80\n")
    proxy = mgr.acquire("account")
    mgr.report_failure(proxy, penalize=False)
    assert proxy.fails == 0
```

Define this helper at the top of `tests/test_proxy_manager.py`:

```python
def make_manager(tmp_path, contents):
    path = tmp_path / "proxies.txt"
    path.write_text(contents, encoding="utf-8")
    manager = ProxyManager(path)
    manager.reload()
    return manager
```

- [ ] **Step 8: Implement expiring cooldown/quarantine and verify GREEN**

Add `quarantine_until` to `Proxy`, set it after the threshold, and clear counters/timestamps in `report_success`. A sticky proxy may be replaced while unhealthy. Use config defaults without importing `config` into parsing tests by allowing constructor overrides.

Run: `.venv\Scripts\python.exe -m pytest tests/test_proxy_manager.py -q`

- [ ] **Step 9: Integrate `ProxyRuntime` into browser options**

Change `build_chrome_args` to accept only a non-secret `server_arg`. Add `add_proxy_extension(options, runtime)` that calls `options.add_argument(f"--load-extension={runtime.extension_dir}")`. Tests must assert the Chrome arguments never contain username or password.

- [ ] **Step 10: Harden network diagnostics**

Make `probe_ip` raise sanitized `AutomationError("PROXY_NETWORK_FAILURE", ..., True, True)` for timeout, request, invalid JSON, or unsuccessful responses. Do not return proxy credentials. Extend tests with mocked request failures.

- [ ] **Step 11: Run focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_proxy_transport.py tests/test_proxy_manager.py tests/test_browser_factory.py tests/test_network_diagnostics.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add core/proxy_manager.py services/proxy_transport.py services/browser_factory.py services/network_diagnostics.py tests/test_proxy_transport.py tests/test_proxy_manager.py tests/test_browser_factory.py tests/test_network_diagnostics.py
git commit -m "feat: add explicit proxy transport and health lifecycle"
```

---

### Task 5: Managed Jobs, Account Locks, and Graceful Cleanup

**Files:**
- Create: `core/job_manager.py`
- Test: `tests/test_job_manager.py`

**Interfaces:**
- Consumes: `AutomationError`, `canonical_account_key`.
- Produces: `JobStatus`, `JobRecord`, `JobContext`, and `JobManager` with `submit`, `get`, `wait`, `list_for_chat`, `request_cancel`, and `shutdown`.
- Worker signature: `Callable[[JobContext], None]`.

- [ ] **Step 1: Write failing lifecycle and duplicate-account tests**

```python
from threading import Event
from core.job_manager import JobManager, JobStatus


def test_job_moves_queued_running_succeeded():
    gate = Event()
    manager = JobManager(max_workers=1)
    job = manager.submit("claim", 10, 20, "a@example.com", lambda ctx: gate.wait(1))
    assert job.status in {JobStatus.QUEUED, JobStatus.RUNNING}
    gate.set()
    assert manager.wait(job.job_id, timeout=2).status == JobStatus.SUCCEEDED
    manager.shutdown()


def test_duplicate_active_account_is_rejected():
    gate = Event()
    manager = JobManager(max_workers=1)
    manager.submit("claim", 10, 20, "a@example.com", lambda ctx: gate.wait(1))
    with pytest.raises(AutomationError) as exc:
        manager.submit("claim", 10, 20, "A@example.com", lambda ctx: None)
    assert exc.value.code == "ACCOUNT_JOB_ACTIVE"
    gate.set()
    manager.shutdown()
```

- [ ] **Step 2: Run tests and verify RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_job_manager.py -q`

- [ ] **Step 3: Implement records, executor boundary, and synchronized transitions**

Use `ThreadPoolExecutor`, a `threading.RLock`, UUID job IDs, UTC timestamps, and a per-job cancellation event. Return snapshots or synchronized records so handlers cannot mutate internal dictionaries directly.

- [ ] **Step 4: Write failing cancellation and driver-cleanup tests**

```python
def test_cancel_sets_event_and_closes_registered_driver():
    started = Event()
    driver = MagicMock()
    manager = JobManager(max_workers=1)

    def worker(ctx):
        ctx.register_driver(driver)
        started.set()
        ctx.cancel_event.wait(2)
        ctx.raise_if_cancelled()

    job = manager.submit("claim", 10, 20, "a@example.com", worker)
    assert started.wait(1)
    assert manager.request_cancel(job.job_id, chat_id=10, user_id=20) is True
    assert manager.wait(job.job_id, 2).status == JobStatus.CANCELLED
    driver.quit.assert_called_once()
    manager.shutdown()


def test_worker_exception_becomes_sanitized_failed_job():
    manager = JobManager(max_workers=1)
    job = manager.submit("claim", 10, 20, "a@example.com",
                         lambda ctx: (_ for _ in ()).throw(RuntimeError("password=secret")))
    result = manager.wait(job.job_id, 2)
    assert result.status == JobStatus.FAILED
    assert "secret" not in result.message
    manager.shutdown()
```

- [ ] **Step 5: Implement cancellation, driver registration, failure sanitation, and shutdown**

`JobContext` owns `cancel_event`, `register_driver`, `unregister_driver`, `raise_if_cancelled`, and `set_waiting_input`. The executor wrapper always quits registered drivers and releases the account key in `finally`. `shutdown` rejects new jobs, sets all cancellation events, and closes drivers before executor shutdown.

- [ ] **Step 6: Verify focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_job_manager.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add core/job_manager.py tests/test_job_manager.py
git commit -m "feat: manage browser jobs and cancellation"
```

---

### Task 6: Per-Job Challenge Registry and Authorization

**Files:**
- Create: `services/bridge_registry.py`
- Create: `tests/fakes.py`
- Modify: `services/captcha_bridge.py`
- Modify: `handlers/common.py`
- Modify: `handlers/ui.py`
- Test: `tests/test_bridge_registry.py`
- Test: `tests/test_handler_security.py`

**Interfaces:**
- Consumes: `JobManager`, `JobContext`, Telegram notifier callback.
- Produces: `BridgeRegistry.register`, `begin`, `resolve`, `cancel`, `pending_for_owner`, and `cleanup_job`.
- Produces: `is_authorized(update) -> bool` and `require_admin` covering messages and callback queries.

- [ ] **Step 1: Create shared test fakes used by handler and browser tests**

Create `tests/fakes.py` with deterministic helpers:

```python
from types import SimpleNamespace
from unittest.mock import AsyncMock


class FakeDriver:
    def __init__(self, elements=None, url="about:blank", body=""):
        self.elements = elements or {}
        self.current_url = url
        self.body = body
        self.page_source = ""

    def find_elements(self, by, selector):
        return self.elements.get(selector, [])

    def find_element(self, by, selector):
        if selector == "body":
            return SimpleNamespace(text=self.body)
        return self.find_elements(by, selector)[0]


def fake_text_update(user_id, chat_id, text):
    message = AsyncMock(text=text, reply_text=AsyncMock(), delete=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=message,
        message=message,
        callback_query=None,
    )


def fake_callback_update(user_id, chat_id, data):
    query = AsyncMock(data=data, answer=AsyncMock(), edit_message_text=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id),
        effective_message=None,
        message=None,
        callback_query=query,
    )
```

Also add this helper. Later tasks extend it rather than creating incompatible variants:

```python
def fake_context(**bot_data):
    context = SimpleNamespace(
        bot_data=bot_data,
        args=[],
        bot=AsyncMock(),
    )
    context.services = bot_data.get("services")
    return context
```

- [ ] **Step 2: Write failing bridge ownership/isolation tests**

```python
from services.bridge_registry import BridgeRegistry


def test_answer_cannot_cross_chat_or_user():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("job-1", chat_id=10, user_id=20)
    request = registry.begin("job-1", "otp", "Ketik OTP")
    assert registry.resolve("job-1", 99, 20, "123456") is False
    assert registry.resolve("job-1", 10, 99, "123456") is False
    assert registry.resolve("job-1", 10, 20, "123456") is True
    assert request.wait().answer == "123456"


def test_two_jobs_have_isolated_pending_requests():
    registry = BridgeRegistry(timeout_seconds=1)
    registry.register("a", 10, 20)
    registry.register("b", 11, 21)
    first = registry.begin("a", "phone", "Phone")
    second = registry.begin("b", "otp", "OTP")
    assert registry.resolve("b", 11, 21, "654321") is True
    assert second.wait().answer == "654321"
    assert first.is_pending is True
```

- [ ] **Step 3: Verify bridge tests RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_bridge_registry.py -q`

- [ ] **Step 4: Implement registry and kind-specific validation**

OTP regex: `^[0-9]{4,10}$`. Phone regex: `^[0-9+() -]{6,24}$`. CAPTCHA acknowledgement: case-insensitive exact `ok`. Invalid input raises `AutomationError("INVALID_CHALLENGE_INPUT", ...)` without resolving the pending request. Cleanup cancels and signals every request belonging to the job.

- [ ] **Step 5: Verify bridge GREEN**

Run: `.venv\Scripts\python.exe -m pytest tests/test_bridge_registry.py -q`

- [ ] **Step 6: Write failing handler authorization tests**

```python
def test_text_from_non_admin_cannot_resolve_challenge(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_text_update(user_id=99, chat_id=10, text="123456")
    registry = MagicMock()
    context = fake_context(bridge_registry=registry)
    asyncio.run(on_text(update, context))
    registry.resolve.assert_not_called()


def test_callback_owner_is_checked_before_cancel(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_USER_IDS", {20})
    update = fake_callback_update(user_id=20, chat_id=999, data="bridge_cancel:job-1")
    registry = MagicMock()
    registry.cancel.return_value = False
    context = fake_context(bridge_registry=registry)
    asyncio.run(on_cancel(update, context))
    registry.cancel.assert_called_once_with("job-1", 999, 20)
```

- [ ] **Step 7: Write a failing screenshot-notification test**

```python
def test_challenge_notification_prefers_screenshot(tmp_path):
    screenshot = tmp_path / "challenge.png"
    screenshot.write_bytes(b"png")
    notifier = MagicMock()
    registry = BridgeRegistry(timeout_seconds=1, notifier=notifier)
    registry.register("job-1", 10, 20)
    registry.begin("job-1", "otp", "Ketik OTP", screenshot_path=screenshot)
    notifier.assert_called_once()
    notice = notifier.call_args.args[0]
    assert notice.screenshot_path == screenshot
    assert notice.callback_data == "bridge_cancel:job-1"
```

- [ ] **Step 8: Implement authorization helpers, screenshot notices, and job-aware keyboard**

`challenge_keyboard(job_id)` emits callback data `bridge_cancel:{job_id}`. `require_admin` extracts `effective_user` and safely replies through `effective_message` or callback query. Challenge handlers must pass chat/user ownership into the registry.

- [ ] **Step 9: Keep a temporary CaptchaBridge compatibility adapter**

Make `CaptchaBridge` delegate to a registered job bridge so existing login/signup signatures can migrate incrementally. Mark it internal in the module docstring; remove direct `context.bot_data["bridge"]` usage in Task 10.

- [ ] **Step 10: Run focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_bridge_registry.py tests/test_handler_security.py tests/test_captcha_bridge.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add services/bridge_registry.py services/captcha_bridge.py handlers/common.py handlers/ui.py tests/fakes.py tests/test_bridge_registry.py tests/test_handler_security.py
git commit -m "feat: isolate and authorize challenge bridges"
```

---

### Task 7: Browser Waits and Positive Login Validation

**Files:**
- Create: `services/browser_waits.py`
- Modify: `services/google_login.py`
- Modify: `services/browser_factory.py`
- Test: `tests/test_browser_waits.py`
- Test: `tests/test_google_login.py`
- Test: `tests/test_browser_factory.py`

**Interfaces:**
- Produces: `normalize_selectors`, `wait_for_any`, `click_first`, `wait_for_transition`.
- Modifies: `login(..., headless: bool = True)` to raise `AutomationError` codes.

- [ ] **Step 1: Write failing selector fallback tests**

```python
def test_wait_for_any_tries_later_selector(monkeypatch):
    driver = FakeDriver({"#missing": [], "input[name=day]": [object()]})
    found = wait_for_any(driver, "#missing, input[name=day]", timeout=0.1)
    assert found is driver.elements["input[name=day]"][0]


def test_click_first_returns_false_when_optional_target_absent():
    driver = FakeDriver({})
    assert click_first(driver, ["#a", "#b"], timeout=0.05, required=False) is False
```

- [ ] **Step 2: Verify RED, implement polling utilities, verify GREEN**

Poll all selectors until the shared deadline; do not allocate the full timeout to each selector. Required misses raise `AutomationError("SELECTOR_NOT_FOUND", ...)`.

Run: `.venv\Scripts\python.exe -m pytest tests/test_browser_waits.py -q`

- [ ] **Step 3: Write failing positive-session tests**

```python
def test_chrome_error_page_is_not_logged_in():
    driver = FakeDriver(url="chrome-error://chromewebdata/", body="")
    assert is_logged_in(driver) is False


def test_unexpected_external_origin_is_not_logged_in():
    driver = FakeDriver(url="https://example.com/", body="Welcome")
    assert is_logged_in(driver) is False


def test_google_account_page_with_account_marker_is_logged_in():
    driver = FakeDriver(url="https://myaccount.google.com/", body="Manage your Google Account")
    assert is_logged_in(driver) is True


def test_headless_captcha_raises_explicit_error():
    driver = FakeDriver(
        elements={"body": [SimpleNamespace(text="Confirm you're not a robot")]},
        url="https://accounts.google.com/challenge/recaptcha",
        body="Confirm you're not a robot",
    )
    driver.page_source = "<iframe src='recaptcha'></iframe>"
    with pytest.raises(AutomationError) as exc:
        resolve_challenges(driver, bridge=MagicMock(), headless=True)
    assert exc.value.code == "CAPTCHA_REQUIRES_VISIBLE_BROWSER"
```

- [ ] **Step 4: Implement login classification and structured errors**

Positive markers must be Google account markers on allowed Google origins. Detect invalid credential text, TOTP requirement, network error URLs, and unknown account states. Replace `_wait_for`/`_click` internals with Task 7 utilities. Never include email or current query string in public messages.

- [ ] **Step 5: Normalize browser UA version**

Pass detected Chrome major into `create_device_profile(chrome_major=...)` rather than choosing a process-global random major. Add a test asserting UA major equals the detected/explicit major. Do not add new fingerprint overrides.

- [ ] **Step 6: Run focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_browser_waits.py tests/test_google_login.py tests/test_browser_factory.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add services/browser_waits.py services/google_login.py services/browser_factory.py services/device_simulator.py tests/test_browser_waits.py tests/test_google_login.py tests/test_browser_factory.py tests/test_device_simulator.py
git commit -m "fix: validate login state and selector fallbacks"
```

---

### Task 8: Page-Driven Signup and Real Resume

**Files:**
- Modify: `services/account_creator.py`
- Test: `tests/test_account_creator.py`
- Test: `tests/test_workflow_integration.py`

**Interfaces:**
- Consumes: `AccountRepository`, browser waits, job-scoped bridge, `AutomationError`.
- Produces: `SignupContext`, `classify_signup_page(driver) -> SignupState`, `AccountCreator.start() -> dict`, and `AccountCreator.resume(email: str) -> dict`.

- [ ] **Step 1: Extend the shared fake driver for scripted signup states**

Add `ScriptedSignupDriver` to `tests/fakes.py`. It accepts an ordered list of `(url, marker)` pages, records values sent to logical fields, and advances only when its explicit `advance()` method is called. Add pytest fixtures in `conftest.py`:

```python
class RecordingElement:
    def __init__(self, driver, logical_name):
        self.driver = driver
        self.logical_name = logical_name

    def clear(self):
        self.driver.typed[self.logical_name] = ""

    def send_keys(self, value):
        self.driver.typed[self.logical_name] = str(value)

    def click(self):
        self.driver.advance()


class ScriptedSignupDriver(FakeDriver):
    def __init__(self, pages):
        self.pages = pages
        self.index = 0
        self.typed = {}
        super().__init__(url=pages[0][0])

    @property
    def marker(self):
        return self.pages[self.index][1]

    def find_elements(self, by, selector):
        if selector == self.marker:
            logical = {
                "input[name=Username]": "username",
                "input[name=Passwd]": "password",
                "input[name=code]": "otp",
                "input[type=tel]": "phone",
            }.get(selector, selector)
            return [RecordingElement(self, logical)]
        if selector == "account-marker" and self.marker == "account-marker":
            return [RecordingElement(self, "account-marker")]
        return []

    def advance(self):
        if self.index < len(self.pages) - 1:
            self.index += 1
            self.current_url = self.pages[self.index][0]

    def typed_into(self, logical_name):
        return self.typed.get(logical_name)


class FakeBridge:
    def __init__(self, answer="123456"):
        self.answer = answer

    def request(self, prompt, kind="captcha", screenshot_path=None):
        return SimpleNamespace(
            answer=self.answer, cancelled=False, timed_out=False
        )


@pytest.fixture
def repository(tmp_path):
    return AccountRepository(tmp_path / "accounts.db", Fernet.generate_key().decode())


@pytest.fixture
def bridge():
    return FakeBridge()


@pytest.fixture
def scripted_driver():
    return ScriptedSignupDriver([
        ("https://accounts.google.com/signup/username", "input[name=Username]"),
        ("https://accounts.google.com/signup/password", "input[name=Passwd]"),
        ("https://myaccount.google.com/", "account-marker"),
    ])
```

Import `SimpleNamespace`, `FakeBridge`, and `ScriptedSignupDriver` in `conftest.py`. The production state handlers may use a selector-to-logical-field adapter so these fakes remain independent from Selenium internals.

- [ ] **Step 2: Write failing persisted-context tests**

```python
def test_resume_reuses_identity_and_local_username(repository, scripted_driver, bridge):
    repository.upsert("saved@gmail.com", {
        "status": "incomplete",
        "signup_context": {
            "first_name": "Budi", "last_name": "Santoso",
            "birth_year": 1995, "birth_month": 4, "birth_day": 12,
            "username": "saved", "email": "saved@gmail.com",
            "password": "ExistingPass1!", "expected_state": "username_pick",
            "last_url": "https://accounts.google.com/signup/...",
            "completed_states": ["names", "birth_gender", "gmail_choice"],
            "attempt_count": 1,
        },
    })
    creator = AccountCreator(scripted_driver, repository, bridge)
    creator.resume("saved@gmail.com")
    assert scripted_driver.typed_into("username") == "saved"
    assert scripted_driver.typed_into("username") != "saved@gmail.com"
    assert repository.get("saved@gmail.com")["signup_context"]["password"] == "ExistingPass1!"
```

- [ ] **Step 3: Verify resume test RED**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_creator.py tests/test_workflow_integration.py -q`

Expected: failure because resume/context interfaces are missing.

- [ ] **Step 4: Add `SignupContext` serialization and one-time identity creation**

Use a dataclass with `to_dict`/`from_dict`. `start()` persists the context before opening Google. `resume(email)` requires an existing incomplete context and increments only `attempt_count`; it never changes identity/password.

- [ ] **Step 5: Write failing page-classification/reconciliation tests**

```python
@pytest.mark.parametrize("marker,state", [
    ("input[name=firstName]", SignupState.NAMES),
    ("input[name=Username]", SignupState.USERNAME_PICK),
    ("input[name=Passwd]", SignupState.PASSWORD),
    ("input[type=tel]", SignupState.PHONE_CHALLENGE),
    ("input[name=code]", SignupState.OTP_CHALLENGE),
])
def test_classify_signup_page_by_visible_marker(marker, state):
    driver = ScriptedSignupDriver([("https://accounts.google.com/signup/x", marker)])
    assert classify_signup_page(driver) == state


def test_unknown_page_fails_instead_of_guessing(repository, bridge):
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/unknown", "div.unknown")
    ])
    creator = AccountCreator(driver, repository, bridge)
    with pytest.raises(AutomationError) as exc:
        creator.resume("saved@gmail.com")
    assert exc.value.code == "SIGNUP_STATE_UNKNOWN"
```

- [ ] **Step 6: Implement the bounded page-driven loop**

At most 20 state transitions per run. For every iteration: cancellation check, classify current page, execute exactly one handler, verify URL/marker transition, append completed state if absent, update expected state and last URL atomically. An unknown or repeated non-transition fails with a structured error and diagnostics.

- [ ] **Step 7: Write failing success-validation test**

```python
def test_exhausted_handlers_without_authenticated_signal_is_not_success(repository, bridge):
    driver = ScriptedSignupDriver([
        ("https://accounts.google.com/signup/recovery", "recovery-optional"),
        ("https://accounts.google.com/signup/complete", "div.unknown"),
    ])
    creator = AccountCreator(driver, repository, bridge)
    with pytest.raises(AutomationError) as exc:
        creator.resume("saved@gmail.com")
    assert exc.value.code == "SIGNUP_SUCCESS_UNVERIFIED"
    assert repository.get("saved@gmail.com")["status"] == "incomplete"
```

- [ ] **Step 8: Implement positive signup completion and failure persistence**

Completion requires an authenticated Google account marker and a URL outside signup. Persist `created` only after both checks. On `AutomationError`, persist `incomplete`, expected state, last URL, error code, sanitized message, and timestamp before re-raising.

- [ ] **Step 9: Run focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_account_creator.py tests/test_workflow_integration.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add services/account_creator.py conftest.py tests/fakes.py tests/test_account_creator.py tests/test_workflow_integration.py
git commit -m "fix: implement persistent page-driven signup resume"
```

---

### Task 9: Strict Checkout Discovery and Error-Aware Retry

**Files:**
- Modify: `services/offer_claim.py`
- Modify: `handlers/claim_handlers.py`
- Test: `tests/test_offer_claim.py`
- Test: `tests/test_workflow_integration.py`

**Interfaces:**
- Consumes: `AutomationError`, `JobContext`, `ProxyManager`.
- Produces: `is_checkout_url(url: str) -> bool`, `should_retry(error: AutomationError, attempt: int, max_attempts: int) -> bool`, and `retry_claim(operation, max_attempts, on_error, sleep_fn, delay_fn) -> str`.

- [ ] **Step 1: Write failing strict URL tests**

```python
@pytest.mark.parametrize("url", [
    "https://payments.google.com/checkout/x",
    "https://one.google.com/checkout?offer=1",
    "https://one.google.com/redeem/x",
])
def test_allowed_https_checkout_urls(url):
    assert is_checkout_url(url) is True


@pytest.mark.parametrize("url", [
    "http://payments.google.com/checkout/x",
    "https://evil.test/?next=payments.google.com/checkout",
    "https://one.google.com/offers",
    "javascript:alert(1)",
])
def test_rejects_unsafe_or_non_checkout_urls(url):
    assert is_checkout_url(url) is False
```

- [ ] **Step 2: Verify RED, implement parsed scheme/host/path allowlist, verify GREEN**

Use `urllib.parse.urlparse`; require `https`, an exact allowed hostname, and an allowed path prefix.

Run: `.venv\Scripts\python.exe -m pytest tests/test_offer_claim.py -q`

- [ ] **Step 3: Write failing retry-policy tests**

```python
def test_retry_only_when_error_is_retryable_and_attempts_remain():
    transient = AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True)
    fatal = AutomationError("INVALID_CREDENTIALS", "Login ditolak.")
    assert should_retry(transient, attempt=0, max_attempts=3) is True
    assert should_retry(transient, attempt=2, max_attempts=3) is False
    assert should_retry(fatal, attempt=0, max_attempts=3) is False


def test_last_attempt_does_not_sleep():
    errors = iter([
        AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True),
        AutomationError("NETWORK_FAILURE", "Jaringan gagal.", True, True),
    ])
    sleep = MagicMock()

    def operation():
        raise next(errors)

    with pytest.raises(AutomationError):
        retry_claim(operation, max_attempts=2, on_error=lambda error, attempt: None,
                    sleep_fn=sleep, delay_fn=lambda: 0)
    assert sleep.call_count == 1
```

- [ ] **Step 4: Implement structured offer errors and retry classification**

`claim_trial` raises `AutomationError` for no offer, unknown page, navigation failure, and unsafe URL. `retry_claim` invokes `operation`, calls `on_error(error, attempt)`, checks `should_retry`, and sleeps only between retryable attempts. The handler's callback penalizes a proxy only when `error.penalize_proxy` is true and persists the last sanitized error. Check `JobContext.cancel_event` before retry and before sleeping.

- [ ] **Step 5: Add deterministic debug capture on browser failures**

Call `dump_browser_debug(driver, job_id, error.code, config.LOGS_DIR)` in one workflow boundary. Remove duplicate best-effort dump logic from `offer_claim.py`.

- [ ] **Step 6: Run focused/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_offer_claim.py tests/test_workflow_integration.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add services/offer_claim.py handlers/claim_handlers.py tests/test_offer_claim.py tests/test_workflow_integration.py
git commit -m "fix: validate checkout URLs and classify retries"
```

---

### Task 10: Application Service Container and Secure Telegram Commands

**Files:**
- Modify: `handlers/auth_handlers.py`
- Modify: `handlers/create_handlers.py`
- Modify: `handlers/claim_handlers.py`
- Modify: `handlers/common.py`
- Modify: `handlers/ui.py`
- Modify: `main.py`
- Test: `tests/test_handler_security.py`
- Test: `tests/test_workflow_integration.py`

**Interfaces:**
- Consumes: repository, job manager, bridge registry, proxy manager.
- Produces: `AppServices(repository, proxy_manager, job_manager, bridge_registry)`.
- Produces: `build_services(data_dir: Path, encryption_key: str, max_workers: int) -> AppServices`.
- Produces: `get_services(context) -> AppServices`.
- Produces commands: `/jobs`, `/cancel`, `/answer`, `/netcheck`, `/account`.
- Produces lifecycle callbacks: `post_init(application)` and `post_shutdown(application)`.

- [ ] **Step 1: Write failing startup-container tests**

```python
def test_build_services_creates_shared_singletons(tmp_path):
    services = build_services(
        data_dir=tmp_path,
        encryption_key=Fernet.generate_key().decode(),
        max_workers=1,
    )
    assert services.repository is services.repository
    assert services.job_manager.max_workers == 1
    assert services.bridge_registry.job_manager is services.job_manager
    services.job_manager.shutdown()


def test_main_rejects_invalid_config_before_building_application(monkeypatch):
    monkeypatch.setattr(config, "validate_runtime_config", lambda: ["ADMIN_USER_IDS wajib diisi"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert "ADMIN_USER_IDS" in str(exc.value)
```

- [ ] **Step 2: Implement `AppServices` and strict startup**

Create a dataclass in `main.py` or `handlers/common.py` containing repository, proxy manager, job manager, and bridge registry. Store it once at `application.bot_data["services"]`. Initialize repository and legacy migration before polling. Remove `_STORE_KEY_CACHE` and per-command `make_store()` creation.

- [ ] **Step 3: Write failing job command tests**

```python
def test_cancel_only_cancels_owned_job():
    services = SimpleNamespace(job_manager=MagicMock(), repository=MagicMock(),
                               bridge_registry=MagicMock(), proxy_manager=MagicMock())
    context = fake_context(services=services)
    context.args = ["job-1"]
    update = fake_text_update(20, 10, "/cancel job-1")
    services.job_manager.request_cancel.return_value = False
    asyncio.run(cmd_cancel(update, context))
    services.job_manager.request_cancel.assert_called_once_with(
        "job-1", chat_id=10, user_id=20
    )


def test_login_message_is_deleted_best_effort(tmp_path):
    update = fake_text_update(20, 10, "/login a@example.com|secret")
    repository = AccountRepository(
        tmp_path / "accounts.db", Fernet.generate_key().decode()
    )
    services = SimpleNamespace(repository=repository)
    context = fake_context(services=services)
    context.args = ["a@example.com|secret"]
    asyncio.run(cmd_login(update, context))
    update.effective_message.delete.assert_awaited_once()
    assert repository.get("a@example.com")["password"] == "secret"
```

- [ ] **Step 4: Migrate create/resume/claim to `JobManager`**

Handlers submit workers and immediately report the job ID. Workers receive `JobContext`, prepare proxy runtime, register driver, create a job-scoped bridge, and clean proxy runtime/bridge/profile lock in `finally`. `/resume` requires an explicit email when multiple incomplete accounts exist.

- [ ] **Step 5: Implement new commands and challenge routing**

- `/jobs`: sanitized jobs for the current chat.
- `/cancel job_id`: owner-checked cancellation.
- `/answer job_id value`: owner-checked explicit challenge response.
- `/netcheck`: probe selected proxy without Google navigation.
- `/account email`: sanitized status, signup state, last error code, and checkout presence; never secrets.

Register callback pattern `^bridge_cancel:[0-9a-f-]+$` and protect text/callback handlers with authorization.

- [ ] **Step 6: Add global error handler and shutdown callback**

Unexpected update errors log correlation data and reply with a generic message. `post_shutdown` cancels bridges, shuts down jobs, and removes expired diagnostics. Do not expose exception text to Telegram.

- [ ] **Step 7: Verify handler/integration/full tests and commit**

Run: `.venv\Scripts\python.exe -m pytest tests/test_handler_security.py tests/test_workflow_integration.py -q`

Run: `.venv\Scripts\python.exe -m pytest -q`

```powershell
git add main.py handlers/auth_handlers.py handlers/create_handlers.py handlers/claim_handlers.py handlers/common.py handlers/ui.py tests/test_handler_security.py tests/test_workflow_integration.py
git commit -m "feat: wire secure managed bot workflows"
```

---

### Task 11: Documentation, Regression Verification, and Local Smoke Checks

**Files:**
- Modify: `README.md`
- Modify: `PROJECT_HISTORY.md`
- Modify: `scripts/smoke_stealth.py`
- Create: `scripts/smoke_runtime.py`
- Modify: `requirements.txt` only if dependency validation proves a pin is necessary.
- Test: all tests.

**Interfaces:**
- Consumes: completed application architecture.
- Produces: documented setup/migration/recovery procedure and non-Google smoke script.

- [ ] **Step 1: Update README configuration and workflow documentation**

Document required encryption key/admin validation, SQLite migration, supported proxy capability matrix, job commands, visible CAPTCHA requirement, debug retention, and the controlled live-test boundary. Remove claims that authenticated SOCKS5, screenshot routing, resume, or network diagnostics work in ways not supported by final code.

- [ ] **Step 2: Update project history with the hardening release**

Add a dated section listing the new architecture, migration behavior, new tests, known external dependencies, and the fact that live Google behavior remains externally variable.

- [ ] **Step 3: Add a runtime smoke script**

`scripts/smoke_runtime.py` must:

```text
1. Generate a temporary Fernet key and temporary directory.
2. Construct AccountRepository, JobManager, BridgeRegistry, and ProxyManager.
3. Perform one encrypted repository write/read.
4. Run one no-browser managed job.
5. Verify challenge ownership using a short synthetic request.
6. Shut down all services.
7. Print only PASS/FAIL checks and no secrets.
```

It must not contact Google or Telegram.

- [ ] **Step 4: Make the existing browser smoke test consistent**

Keep it non-Google. Use detected Chrome major for the UA, canonical smoke profile naming, managed driver cleanup, and optional proxy capability validation. Do not add new fingerprint-evasion checks.

- [ ] **Step 5: Run complete automated verification**

Run:

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m compileall -q main.py config.py core services handlers scripts
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe scripts\smoke_runtime.py
git diff --check
```

Expected:

- All tests pass with no new warnings from project code.
- Compileall exits zero.
- Pip reports no broken requirements.
- Runtime smoke prints PASS and exits zero.
- Git diff check prints nothing.

- [ ] **Step 6: Run the non-Google Chrome smoke test**

Run: `.venv\Scripts\python.exe scripts\smoke_stealth.py`

Expected: Chrome launches, visits only the configured non-Google diagnostic page, writes a screenshot, and closes cleanly. If network access or Chrome itself blocks the test, record the exact external blocker; do not mark the browser smoke check as passed.

- [ ] **Step 7: Review secrets and repository state**

Run:

```powershell
git status --short
git grep -n -I -E "(password|token|secret)=[^[:space:]]+" -- . ":(exclude).env.example" ":(exclude)docs/**"
```

Confirm runtime databases, proxy extensions, credentials, screenshots, and profiles are not staged. Preserve unrelated user files.

- [ ] **Step 8: Commit documentation and smoke checks**

```powershell
git add README.md PROJECT_HISTORY.md scripts/smoke_runtime.py scripts/smoke_stealth.py requirements.txt
git commit -m "docs: finalize hardened runtime workflow"
```

- [ ] **Step 9: Controlled live verification checkpoint**

Stop and request that the operator configure `.env` and account credentials locally. Do not ask for credentials in chat. With explicit confirmation, run `/netcheck` when a proxy exists, then use `HEADLESS=0` to verify one existing operator-owned account through login and offer discovery. Stop before checkout activation and report live results separately from automated verification.

---

## Final Acceptance Checklist

- [ ] `config.validate_runtime_config()` rejects missing token, admin, and Fernet key.
- [ ] SQLite repository passes CRUD, encryption, migration, and concurrent update tests.
- [ ] Account/profile duplicate jobs are rejected.
- [ ] Challenge answers and cancellation cannot cross user, chat, or job boundaries.
- [ ] `/resume` reuses persisted identity and reconciles actual page state.
- [ ] Authenticated HTTP proxy configuration never places credentials on the Chrome command line.
- [ ] Authenticated SOCKS5 fails explicitly before browser launch.
- [ ] Proxy quarantine expires and only transport failures penalize proxy health.
- [ ] Login requires positive Google account markers.
- [ ] Checkout detection uses exact HTTPS host/path rules.
- [ ] Retry policy does not retry fatal errors or sleep after the final attempt.
- [ ] Debug HTML is sanitized and artifacts expire.
- [ ] All Telegram entry points enforce admin and ownership checks.
- [ ] Managed shutdown cancels bridges and closes drivers/workers.
- [ ] Full pytest, compileall, pip check, runtime smoke, and non-Google Chrome smoke complete successfully.
- [ ] No credentials or runtime artifacts are staged.
- [ ] Live Google verification, when authorized and locally configured, stops before activation.
