"""Konfigurasi terpusat: env parsing, URL Google, keyword, selector."""
import os
import re
from pathlib import Path

ROOT = Path(__file__).parent
DATA_DIR = ROOT / "data"
LOGS_DIR = ROOT / "logs"
PROFILES_DIR = ROOT / "chrome_profiles"
for d in (DATA_DIR, LOGS_DIR, PROFILES_DIR):
    d.mkdir(exist_ok=True)


def _load_local_env(path: Path = ROOT / ".env") -> None:
    """Parser .env ringan (pola autopixel) — tanpa dependency."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = re.sub(r"\s+#.*$", "", val).strip().strip('"').strip("'")
        if not val:
            continue  # nilai kosong dianggap tidak diset (default tetap berlaku)
        os.environ.setdefault(key.strip(), val)


_load_local_env()


def _env_text(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _env_flag(key: str, default: bool = False) -> bool:
    return os.environ.get(key, str(default)).strip().lower() in ("1", "true", "yes", "y")


def _env_int(key: str, default: int = 0) -> int:
    try:
        return int(os.environ.get(key, default))
    except (TypeError, ValueError):
        return default


def _parse_admin_ids(raw: str | None) -> tuple[set[int], bool]:
    values = set()
    malformed = False
    if raw is None:
        return values, malformed
    for raw_value in raw.replace(";", ",").split(","):
        token = raw_value.strip()
        if not token:
            malformed = True
            continue
        try:
            values.add(int(token))
        except (TypeError, ValueError):
            malformed = True
    return values, malformed


def _env_admin_ids(key: str = "ADMIN_USER_IDS") -> set[int]:
    return _parse_admin_ids(os.environ.get(key))[0]


# --- Telegram ---
TELEGRAM_BOT_TOKEN = _env_text("TELEGRAM_BOT_TOKEN")
ADMIN_USER_IDS = _env_admin_ids()
ENCRYPTION_KEY = _env_text("ENCRYPTION_KEY")
HEADLESS = _env_flag("HEADLESS", True)

# --- Runtime ---
MAX_RETRIES = _env_int("MAX_RETRIES", 3)
MANUAL_TIMEOUT_SECONDS = _env_int("MANUAL_TIMEOUT_SECONDS", 300)
STEP_DELAY_RANGE = (1.5, 4.0)          # jeda humanized antar aksi
RETRY_DELAY_RANGE = (15.0, 30.0)       # jeda antar attempt
SESSION_TTL_SECONDS = _env_int("SESSION_TTL_SECONDS", 1800)
MAX_BROWSER_WORKERS = _env_int("MAX_BROWSER_WORKERS", 1)
DEBUG_ARTIFACT_RETENTION_DAYS = _env_int("DEBUG_ARTIFACT_RETENTION_DAYS", 7)
PROXY_COOLDOWN_SECONDS = _env_int("PROXY_COOLDOWN_SECONDS", 90)
PROXY_QUARANTINE_SECONDS = _env_int("PROXY_QUARANTINE_SECONDS", 300)
PROXIES_FILE = ROOT / "proxies.txt"

_INTEGER_ENV_KEYS = (
    "MAX_RETRIES",
    "MANUAL_TIMEOUT_SECONDS",
    "SESSION_TTL_SECONDS",
    "MAX_BROWSER_WORKERS",
    "DEBUG_ARTIFACT_RETENTION_DAYS",
    "PROXY_COOLDOWN_SECONDS",
    "PROXY_QUARANTINE_SECONDS",
)


def validate_runtime_config() -> list[str]:
    from cryptography.fernet import Fernet

    errors = []
    for key in _INTEGER_ENV_KEYS:
        raw_value = os.environ.get(key)
        if raw_value is None:
            continue
        try:
            int(raw_value)
        except (TypeError, ValueError):
            errors.append(f"{key} wajib berupa bilangan bulat")
    if not TELEGRAM_BOT_TOKEN:
        errors.append("TELEGRAM_BOT_TOKEN wajib diisi")
    if not ADMIN_USER_IDS:
        errors.append("ADMIN_USER_IDS wajib berisi minimal satu admin")
    elif any(admin_id <= 0 for admin_id in ADMIN_USER_IDS):
        errors.append("ADMIN_USER_IDS wajib berisi bilangan bulat positif")
    _, malformed_admin_ids = _parse_admin_ids(os.environ.get("ADMIN_USER_IDS"))
    if malformed_admin_ids:
        errors.append("ADMIN_USER_IDS berisi token yang tidak valid")
    try:
        Fernet(ENCRYPTION_KEY.encode())
    except Exception:
        errors.append("ENCRYPTION_KEY wajib berupa Fernet key yang valid")
    if not 1 <= MAX_BROWSER_WORKERS <= 4:
        errors.append("MAX_BROWSER_WORKERS harus 1-4")
    if not 1 <= DEBUG_ARTIFACT_RETENTION_DAYS <= 30:
        errors.append("DEBUG_ARTIFACT_RETENTION_DAYS harus 1-30")
    return errors

# --- URL Google ---
LOGIN_URL = "https://accounts.google.com/signin/v2/identifier"
SIGNUP_URL = "https://accounts.google.com/signup/v2/createaccount"
OFFERS_URL = "https://one.google.com/offers"
PLANS_URL = "https://one.google.com/about/plans"
WARMUP_URL = "https://news.google.com"
MYACCOUNT_URL = "https://myaccount.google.com"

OFFER_KEYWORDS = [
    "gemini pro", "gemini advanced", "ai premium", "google one ai",
    "12 month", "12-month", "free trial", "trial", "claim", "redeem",
    "activate", "get started",
]
CHECKOUT_URL_PATTERNS = [
    "payments.google.com", "one.google.com/checkout", "one.google.com/redeem",
    "one.google.com/enrollment", "partner-eft-onboard",
    "store.google.com/subscriptions", "play.google.com/store/account",
]

# --- Selector (kumpulan terpusat agar mudah dipatch saat Google mengubah UI) ---
LOGIN_SELECTORS = {
    "email_input": '#identifierId, input[name="identifier"], input[type="email"]',
    "email_next": "#identifierNext",
    "password_input": 'input[name="Passwd"], input[autocomplete="current-password"]',
    "password_next": "#passwordNext",
    "totp_input": "#totpPin",
    "totp_next": "#totpNext",
    "try_another_way": 'button[data-challengetype], ul li div[data-challengeindex]',
}

SIGNUP_SELECTORS = {
    "first_name": 'input[name="firstName"]',
    "last_name": 'input[name="lastName"]',
    "next_button": 'div[role="button"] span, button span',
    "day": '#day, input[name="day"]',
    "month": 'select#month, select[name="month"]',
    "year": '#year, input[name="year"]',
    "gender": 'select#gender, select[name="gender"]',
    "gmail_radio_create": 'div[role="radio"][data-value="custom"], #customOption',
    "username_input": 'input[name="Username"]',
    "password_input": 'input[name="Passwd"]',
    "password_confirm": 'input[name="PasswdAgain"]',
    "phone_input": 'input[name="phoneNumber"], input[type="tel"]',
    "otp_input": 'input[name="code"], #code',
    "skip_button": 'span.skip, button span.skip',
    "yes_enroll": 'button span.agree, div[role="button"].agree',
}
