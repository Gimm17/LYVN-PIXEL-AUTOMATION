# LYVN Pixel Automation Reliability Hardening Design

**Date:** 2026-08-26

**Status:** Approved for planning

**Environment:** Windows 11 local, Python 3.10+, Google Chrome

**Scope:** Security, correctness, persistence, concurrency, proxy transport, challenge handling, observability, and testability

## 1. Objective

Harden the existing Telegram-controlled browser automation so that it behaves predictably, preserves state safely, rejects unsafe configuration, and can be validated without performing a purchase or final offer activation.

The implementation must support legitimate use with accounts controlled by the operator. It must not add bulk-account orchestration, CAPTCHA solving, eligibility bypasses, advanced anti-detection techniques, or automatic checkout completion.

## 2. Success Criteria

The hardening is complete when all of the following are true:

1. The application refuses to start without a valid Telegram token, at least one admin ID, and a valid persistent Fernet key.
2. Every command, challenge answer, and cancellation is authorized against both the admin ID and the chat that owns the job.
3. Account data is transactionally stored in SQLite, with sensitive account payloads encrypted by Fernet.
4. Existing encrypted JSON data is imported once when present and preserved as a backup.
5. Only one active browser job can use a given account or Chrome profile at a time.
6. Browser concurrency is bounded by configuration and jobs have observable lifecycle states.
7. A challenge belongs to exactly one job and chat, includes a screenshot when available, and cannot be resolved by another chat.
8. `/resume` reuses the persisted signup identity and reconciles the saved state with the page currently displayed by Google.
9. Browser proxy configuration never silently discards authentication credentials.
10. HTTP/HTTPS proxies with and without authentication and unauthenticated SOCKS5 proxies have explicit, tested configuration paths. Unsupported authenticated SOCKS5 configurations fail before Chrome launches.
11. Proxy health uses expiring cooldown and quarantine windows and distinguishes network failures from application or selector failures.
12. Selector fallback tries every configured selector and success is based on an observable page transition or final account state.
13. Errors use stable codes, user-facing messages are sanitized, and diagnostic artifacts follow a retention policy.
14. Unit and integration tests cover the new repository, job isolation, challenge isolation, state reconciliation, proxy capability checks, retry classification, and migration.
15. A controlled live verification can prove login and offer discovery for an operator-owned account without activating checkout.

## 3. Non-Goals

- Automatically completing checkout, payment, subscription activation, or offer redemption.
- Circumventing Google eligibility, identity, rate, or abuse controls.
- Automated CAPTCHA solving.
- Bulk signup, distributed workers, VPS deployment, or database servers.
- Provider-specific proxy purchasing or provider recommendations.
- Strengthening browser fingerprint evasion. Existing emulation may be normalized for internal consistency, but no new evasion surface will be added.

## 4. Architectural Approach

The application remains a local Python process using `python-telegram-bot` and Selenium. The current global mutable runtime state is replaced by three application-scoped services:

```text
Telegram handlers
       |
       +--> JobManager ----------> bounded ThreadPoolExecutor
       |        |                         |
       |        +--> BridgeRegistry       +--> browser workflow
       |        +--> ProfileLockRegistry          |
       |                                          +--> AccountRepository
       |                                          +--> ProxyManager
       |
       +--> AccountRepository --> SQLite + Fernet-encrypted payload
       +--> ProxyManager ------> parsed capability + health state
```

The services are created once during application startup and stored in `application.bot_data`. Handlers obtain shared services from that container rather than constructing independent stores or global bridges.

## 5. Component Design

### 5.1 Runtime validation

`config.validate_runtime_config()` returns a list of actionable configuration errors. `main()` calls it before constructing the Telegram application and exits with a concise error if any required value is invalid.

Required production configuration:

- `TELEGRAM_BOT_TOKEN`: non-empty.
- `ADMIN_USER_IDS`: at least one positive integer.
- `ENCRYPTION_KEY`: valid URL-safe Fernet key.
- `MAX_BROWSER_WORKERS`: integer from 1 through 4, default 1.
- `DEBUG_ARTIFACT_RETENTION_DAYS`: integer from 1 through 30, default 7.

No ephemeral encryption key is generated in production. Tests may inject a generated key directly.

### 5.2 AccountRepository

Create `core/account_repository.py` backed by the standard-library `sqlite3` module. A single repository instance owns initialization and migration. Each operation uses a short-lived SQLite connection configured with a busy timeout and WAL journal mode.

Schema:

```sql
CREATE TABLE accounts (
    email TEXT PRIMARY KEY,
    encrypted_payload BLOB NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
```

The encrypted payload is a JSON object. It may contain password, TOTP secret, account status, checkout URL, signup context, and last error. Encrypting the complete payload prevents sensitive values and email-related metadata from being spread across columns. The email remains the lookup key and is therefore not encrypted; the database itself must remain gitignored.

Repository operations use explicit transactions and optimistic `revision` increments. The public interface is:

```python
class AccountRepository:
    def get(self, email: str) -> dict | None: ...
    def upsert(self, email: str, fields: dict) -> dict: ...
    def list_emails(self) -> list[str]: ...
    def delete(self, email: str) -> None: ...
    def find_by_status(self, status: str) -> list[str]: ...
```

Migration checks for `data/accounts.json` only when the database metadata does not contain `legacy_json_migrated`. It decrypts the legacy file using the configured key, imports all entries transactionally, records migration completion, and renames the source to `accounts.json.migrated.bak`. A failed migration rolls back and leaves the legacy file untouched.

### 5.3 JobManager

Create `core/job_manager.py`. A job is represented by immutable identity fields and synchronized mutable status:

```text
job_id, kind, chat_id, user_id, account_key,
status, created_at, started_at, finished_at,
cancel_requested, error_code, message
```

Allowed statuses:

```text
queued -> running -> waiting_input -> running -> succeeded
                                      |          |
                                      +--------> failed
                                      +--------> cancelled
```

`JobManager` owns a `ThreadPoolExecutor(max_workers=MAX_BROWSER_WORKERS)`. It rejects a submission when another non-terminal job owns the same `account_key`. It exposes `submit`, `list_for_chat`, `get`, `request_cancel`, and `shutdown`.

Worker exceptions are caught at the executor boundary, converted to sanitized error records, and reported to Telegram. Application shutdown requests cancellation and closes active drivers through workflow cleanup callbacks.

### 5.4 Profile locking and naming

Create `core/profile_paths.py` with:

```python
def canonical_account_key(email: str) -> str: ...
def profile_path_for(email: str) -> Path: ...
```

The canonical key is a lowercase normalized email. The filesystem name is a deterministic SHA-256 prefix, avoiding unsafe characters and preventing accidental disclosure of the email in directory listings. `/create`, `/resume`, and `/claim` all call the same function.

The `JobManager` account lock is the primary profile lock. A lock-file inside the profile directory provides defense in depth against a second application process. A stale lock is removed only after verifying its recorded process no longer exists.

### 5.5 BridgeRegistry and challenge flow

Replace `context.bot_data["bridge"]` with a `BridgeRegistry` keyed by `job_id`. Each bridge request records `job_id`, `chat_id`, `user_id`, challenge kind, creation time, and optional screenshot path.

Challenge flow:

1. The worker captures a screenshot when the driver is available.
2. The bridge transitions the job to `waiting_input`.
3. The notifier sends the screenshot or a text fallback with the job ID and an inline Cancel button.
4. The text handler resolves only the oldest pending challenge owned by the same chat and admin user. An optional `/answer job_id value` command resolves an explicit job.
5. Input is validated by challenge kind: OTP must be 4-10 digits; phone input permits digits, spaces, `+`, `-`, and parentheses; CAPTCHA acknowledgement accepts only `ok` after visible completion.
6. Timeout, cancellation, worker failure, or job completion unregisters the bridge and deletes temporary screenshot references.

CAPTCHA cannot be requested in headless mode. When the page classifier detects CAPTCHA while headless, the attempt fails with `CAPTCHA_REQUIRES_VISIBLE_BROWSER` and explains how to retry with `HEADLESS=0`.

### 5.6 Signup workflow and real resume

Replace the fixed one-pass loop with a page-driven state machine. Persisted `signup_context` contains:

```json
{
  "first_name": "...",
  "last_name": "...",
  "birth_year": 1995,
  "birth_month": 4,
  "birth_day": 12,
  "username": "local-part-only",
  "email": "local-part@gmail.com",
  "password": "...",
  "expected_state": "phone_challenge",
  "last_url": "https://accounts.google.com/...",
  "completed_states": ["names", "birth_gender"],
  "attempt_count": 1
}
```

The state machine repeatedly performs these operations:

1. Inspect URL, visible form fields, and stable page markers.
2. Classify the actual page into a `SignupState`.
3. Compare actual state with persisted expected/completed states.
4. Execute only the handler for the actual state.
5. Verify a state transition before recording completion.
6. Persist the new URL and state atomically.

`/create` creates the context exactly once. `/resume [email]` loads that context and never generates a new identity or password. If no email is supplied, it resumes only when exactly one incomplete account exists; otherwise it asks the operator to select one.

If Google restarts the form at an earlier page, the state machine replays that page using the same stored identity. If the page is later than the saved state, the observed page wins and the repository records reconciliation. Unknown pages fail with `SIGNUP_STATE_UNKNOWN` and capture diagnostics rather than guessing.

Signup success requires an authenticated session signal plus navigation outside the signup workflow. Merely exhausting the list of handlers is not success.

### 5.7 Selector and wait utilities

Create `services/browser_waits.py` with reusable utilities:

```python
def wait_for_any(driver, selectors: str | list[str], timeout: float): ...
def click_first(driver, selectors: str | list[str], timeout: float) -> bool: ...
def wait_for_transition(driver, previous_url: str, markers: list[str], timeout: float) -> bool: ...
```

Comma-separated selector configuration is normalized to a list and every selector is attempted. Required actions fail with `SELECTOR_NOT_FOUND`; optional actions return `False`. Fixed sleeps remain only as short human-facing pacing, never as the sole correctness condition.

### 5.8 Login validation

`is_logged_in()` must require a positive account signal. A URL outside `accounts.google.com` is insufficient. Chrome error pages, network error pages, consent pages, and unexpected origins are explicitly rejected.

Login errors are classified into stable codes including:

```text
INVALID_CREDENTIALS
TOTP_REQUIRED
CHALLENGE_TIMEOUT
CAPTCHA_REQUIRES_VISIBLE_BROWSER
LOGIN_STATE_UNKNOWN
NETWORK_FAILURE
SELECTOR_NOT_FOUND
```

The workflow never includes raw passwords, TOTP secrets, proxy credentials, HTML, or full exception representations in Telegram messages.

### 5.9 Proxy configuration and health

Extend the proxy model with an explicit capability result:

```python
ProxyCapability(
    supported: bool,
    mode: "direct" | "chrome-arg" | "auth-extension",
    reason: str,
)
```

Supported behavior:

- Direct connection: allowed when no proxy is configured.
- HTTP/HTTPS without credentials: Chrome `--proxy-server` argument.
- SOCKS5 without credentials: Chrome `--proxy-server` argument.
- HTTP/HTTPS with credentials: a per-job Manifest V3 extension that configures the proxy and answers proxy authentication challenges.
- SOCKS5 with credentials: rejected before launch with `PROXY_AUTH_UNSUPPORTED` until a separately tested transport is introduced.

Generated proxy extensions live in a job-specific temporary directory, are excluded from logs, and are deleted after browser shutdown. Credentials are never placed in command-line arguments.

Before a browser workflow, `probe_ip()` runs when a proxy is configured. Failure prevents Google navigation. The result records only non-sensitive IP classification and country information. A second browser-side IP check may be used in the controlled smoke test to verify that Chrome uses the same route.

Proxy health distinguishes:

- transport/network/authentication errors, which increment failure counters;
- Google credential, eligibility, selector, or challenge errors, which do not penalize the proxy.

Cooldown expires after 90 seconds by default. Quarantine starts after three transport failures and expires after 300 seconds by default. Success resets both counters. Health state remains in memory and is reset on application restart.

### 5.10 Claim workflow and retry policy

Claim remains limited to discovering and returning a checkout/redeem URL. It must not complete activation.

Retry policy is error-aware:

- Retry browser crash, navigation timeout, transient network error, or proxy transport failure.
- Do not retry invalid credentials, missing TOTP, unsupported proxy, ineligible account, CAPTCHA requiring visible mode, or selector/state errors without changed conditions.
- Do not sleep after the final attempt.
- Persist `last_error_code`, sanitized `last_error_message`, and timestamp.

Offer discovery verifies that the detected URL matches an allowlist of HTTPS host/path patterns. Substring matching alone is insufficient. The original offer page must never be accepted as checkout.

### 5.11 Commands

Existing commands remain compatible:

```text
/start, /help, /login, /accounts, /create, /resume,
/claim, /links, /status
```

Add:

```text
/jobs                 list jobs owned by the current chat
/cancel job_id        cancel an owned non-terminal job
/answer job_id value  answer a specific pending challenge
/netcheck             validate configured proxy route without visiting Google
/account email        show sanitized account and signup status
```

`/login` remains an operator command but the bot immediately deletes the Telegram message containing credentials when permissions allow. The response never echoes the password or TOTP secret. Documentation recommends setting credentials through a local import command for live testing when message deletion cannot be guaranteed.

### 5.12 Error model and diagnostics

Create `core/errors.py` containing `AutomationError(code, public_message, retryable, penalize_proxy)`. Internal exceptions are logged with correlation fields `job_id`, `command`, and sanitized account key.

Diagnostics capture screenshot, current URL, and HTML for browser errors. Artifact names contain job ID and error code, not email. A sanitizer removes password-like input values and common token patterns from HTML before writing it. `cleanup_debug_artifacts()` deletes artifacts older than the configured retention period at startup and after each completed job.

### 5.13 Graceful shutdown

Application startup creates the repository, proxy manager, bridge registry, and job manager. Shutdown performs:

1. Reject new jobs.
2. Request cancellation of active jobs.
3. Resolve waiting bridges as cancelled.
4. Close registered browser drivers.
5. Wait a bounded interval for workers.
6. Shut down the executor.

Daemon threads are replaced by managed executor workers so failures and shutdown are observable.

## 6. Security Requirements

- All Telegram entry points, including text and callback handlers, enforce admin and chat ownership.
- Secrets are never logged or returned in error messages.
- Telegram messages containing `/login` credentials are deleted best-effort.
- Fernet key validation occurs before repository access.
- Database, legacy backups, temporary proxy extensions, screenshots, HTML, and Chrome profiles remain gitignored.
- Temporary proxy extension files are removed after each job.
- Debug artifacts have bounded retention.
- External live testing uses only operator-controlled accounts and stops before final activation.

## 7. Testing Strategy

### Unit tests

- Runtime configuration validation.
- Fernet repository CRUD and optimistic revision behavior.
- Legacy JSON migration success, rollback, and idempotence.
- Canonical profile path stability.
- Job lifecycle, duplicate account rejection, cancellation, and exception capture.
- Bridge ownership, validation, timeout, cleanup, and isolation.
- Signup page classification and state reconciliation.
- Selector fallback and transition waits.
- Login positive/negative session signals.
- Proxy capability matrix, extension manifest generation, and secret redaction.
- Proxy cooldown/quarantine expiry and error classification.
- Checkout URL host/path allowlist.
- Diagnostic sanitizer and retention.

### Integration tests

- Concurrent account updates against SQLite.
- Telegram handler authorization using mocked updates.
- Job submission through handler into a fake browser workflow.
- Resume using a scripted fake driver across multiple page states.
- Authenticated HTTP proxy extension configuration without contacting Google.
- Worker failure cleans bridge, driver registration, profile lock, and temporary extension.

### Local smoke tests

- Start bot with intentionally invalid configuration and verify fail-fast messages.
- Launch Chrome without Google navigation and verify profile creation and cleanup.
- Run `/netcheck` against direct connection or a user-supplied proxy.

### Controlled live verification

After automated tests pass, the operator configures credentials locally. The live sequence is:

1. Run `/netcheck` if a proxy is configured.
2. Start Chrome with `HEADLESS=0`.
3. Verify login for one operator-owned existing account.
4. Verify challenge routing if Google requests it.
5. Navigate to the offer page and identify an eligible CTA or a clear ineligible result.
6. Capture the checkout URL if offered, but do not activate it.

No automated account creation is required for the first live validation.

## 8. Rollout Order

1. Add errors, validation, repository, and migration.
2. Add canonical profile paths and managed jobs.
3. Add bridge registry and secure handlers.
4. Add selector/wait utilities and login validation.
5. Implement page-driven signup and real resume.
6. Implement proxy capabilities, authenticated HTTP extension, and health expiry.
7. Harden claim retry and checkout validation.
8. Add commands, diagnostics, cleanup, and graceful shutdown.
9. Run full automated verification and local smoke tests.
10. Perform the controlled live verification only after operator credentials and any proxy configuration are provided locally.

## 9. Compatibility and Migration

- Existing Telegram command names remain available.
- Existing `.env` keys continue to work, with new validation and additional optional keys.
- Existing `proxies.txt` formats continue to parse, but unsupported authentication combinations now fail explicitly.
- Existing encrypted `data/accounts.json` is imported automatically when present and valid.
- Existing Chrome profile directory names are not reused automatically because the new canonical paths do not expose email addresses. Operators may log in again, or a separate explicit migration utility can move a selected profile after validation.

## 10. Acceptance Boundary

Passing unit tests alone is not sufficient. Completion requires all automated tests, compilation, dependency validation, configuration smoke tests, and the non-Google browser smoke test to pass. Live Google verification is reported separately because it depends on operator-supplied credentials, current external UI, account eligibility, and optional proxy access.
